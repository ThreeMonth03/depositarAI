"""Run two independent BFFs against a disposable, authenticated CPU Redis."""

import asyncio
import json
import os
import tempfile
import unittest
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest import mock

import httpx
from redis.exceptions import (
    OutOfMemoryError,
    ResponseError,
)
from redis.exceptions import (
    TimeoutError as RedisTimeoutError,
)

from depositarai.api.conversation.condition_edits import ConditionEditRequest
from depositarai.api.conversation.public_replies import (
    MAX_OVERVIEW_DATASETS,
    OverviewRequest,
    OverviewResponse,
)
from depositarai.api.conversation.turn_replies import TurnResponse
from depositarai.api.conversation.wire_types import SearchState, TurnRequest
from depositarai.api.retrieval.schemas import (
    Card,
    RetrievalResponse,
    RetrievalText,
)
from depositarai.catalog.formats import MAX_EXTENSION_CHARS
from depositarai.planning.predicates import FORMATS
from depositarai.secrets import read_secret
from depositarai.trace.contract import NOTICE_VERSION
from depositarai.transport.version import CONVERSATION_CONTRACT_VERSION
from depositarai.website_backend.app import (
    UserTurn,
    _session_store,
    _upstream_turn,
    create_app,
)
from depositarai.website_backend.previous_results import (
    PreviousResults,
    encode_previous_results,
    restore_previous_results,
)
from depositarai.website_backend.redis_sessions import (
    _READ_TURN,
    _UPDATE,
    KEY_PREFIX,
    SCHEMA,
    RedisSessions,
    _CatalogState,
    _decode,
    _encode,
    _encode_catalog,
    _encode_metadata,
    _encode_overview_sources,
    _Record,
    _restore_catalog,
    _restore_metadata,
    _restore_overview_sources,
    _TurnMetadata,
)
from depositarai.website_backend.session_limits import (
    MAX_SESSION_STATE_BYTES,
    REDIS_MAX_MEMORY,
    SESSION_CAPACITY,
    SNAPSHOT_CAPACITY,
)
from depositarai.website_backend.sessions import Session, SessionError
from depositarai.website_backend.upstream import UpstreamError
from tests.support.session_cache_fixture import GenerationCacheFixture
from tests.support.web_support import (
    ORIGIN,
    SETTINGS,
    FakeUpstream,
    plain_search,
)


def redis_bytes(value):
    """Encode a value as the Redis client sends it."""
    return value.encode() if isinstance(value, str) else value


class SessionSchemaTests(unittest.TestCase):
    def test_wire_and_session_field_changes_require_a_contract_version(self):
        models = (
            TurnRequest,
            ConditionEditRequest,
            TurnResponse,
            _Record,
            _CatalogState,
            PreviousResults,
            _TurnMetadata,
        )
        fields = {}
        for model in models:
            schema = model.model_json_schema()
            definitions = {**schema.get("$defs", {}), model.__name__: schema}
            fields[model.__name__] = {
                name: sorted(definition["properties"])
                for name, definition in definitions.items()
                if "properties" in definition
            }
        fingerprint = sha256(json.dumps(fields, sort_keys=True).encode())
        self.assertEqual(
            (
                28,
                "d7a92e80e403ff6261ef7d98ac47243b"
                "9ca3f7f55ee02e6d8e469d62336d55e9",
            ),
            (CONVERSATION_CONTRACT_VERSION, fingerprint.hexdigest()),
            "Add an entry to CHANGES in transport/version.py. Review the "
            "changed fields and the rollback, then update this pair.",
        )

    def test_a_lost_confirmation_confirms_no_dataset(self):
        overview = OverviewRequest(
            query="河川水質",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=["00000000-0000-4000-8000-000000000001"],
        )
        for sources in (None, [], [1]):
            saved = Session(
                1,
                overview=overview.model_copy(
                    update={"confirmed_sources": sources}
                ),
                overview_version=2,
            )
            kept = _encode_overview_sources(saved)
            stale = _encode_overview_sources(
                replace(saved, overview_version=1)
            )
            for raw, expected in ((kept, sources), (None, []), (stale, [])):
                with self.subTest(sources=sources, raw=raw):
                    session = Session(1, overview=overview, overview_version=2)
                    _restore_overview_sources(session, raw)
                    self.assertEqual(
                        expected, session.overview.confirmed_sources
                    )

    def test_the_size_limit_counts_bytes(self):
        store = RedisSessions("redis.invalid", "password")
        session = Session(
            1,
            client="a" * 32,
            version=1,
            has_previous_results=True,
            previous_dataset_ids=("00000000-0000-0000-0000-000000000001",),
            message="水" * 512,
        )

        def save(limit):
            with (
                mock.patch.object(store, "_script") as script,
                mock.patch(
                    "depositarai.website_backend.redis_sessions.MAX_SESSION_STATE_BYTES",
                    limit,
                ),
            ):
                asyncio.run(store._update("key", b"", session, "b" * 32))
            _, _, _, record, _, *others = script.await_args.args
            return sum(len(redis_bytes(part)) for part in (record, *others))

        size = save(MAX_SESSION_STATE_BYTES)
        self.assertGreater(size, 3 * 512)
        self.assertEqual(size, save(size))
        with self.assertRaisesRegex(ValueError, "exceeds its reserved size"):
            save(size - 1)

    def test_focus_and_catalog_clarification_survive_the_session_round_trip(
        self,
    ):
        first = "00000000-0000-0000-0000-000000000001"
        second = "00000000-0000-0000-0000-000000000002"
        saved = Session(
            1,
            version=3,
            has_previous_results=True,
            previous_dataset_ids=(first, second),
            focused_dataset_id=second,
            record_question="這份檔案有多大？",
            message="找河川水質，不要 PDF",
        )
        restored = Session(1, version=3)
        restore_previous_results(restored, encode_previous_results(saved))
        self.assertEqual(
            saved.previous_dataset_ids, restored.previous_dataset_ids
        )
        self.assertEqual(second, restored.focused_dataset_id)
        self.assertEqual(saved.record_question, restored.record_question)
        self.assertEqual(saved.message, restored.message)
        self.assertTrue(restored.has_previous_results)

    def test_records_keep_the_schema_that_an_older_website_reads(self):
        session = Session(
            expires=0, state=SearchState(topic="氣候"), version=1
        )
        encoded = _encode(session)
        record = json.loads(encoded)
        self.assertEqual(2, record["schema_version"])
        self.assertIsNone(record["pending"])
        self.assertEqual(session, _decode(encoded))

    def test_literal_topic_words_survive_a_stored_record(self):
        # Planner sentinels are dropped at model admission; a user who
        # searches for the same words keeps them through a session resume.
        for topic in ("Keep", "ＣＬＥＡＲ"):
            with self.subTest(topic=topic):
                saved = {
                    "schema_version": SCHEMA,
                    "owner": "a" * 64,
                    "client": "a" * 32,
                    "version": 1,
                    "state": {"topic": topic, "formats": {"include": ["CSV"]}},
                    **dict.fromkeys(
                        (
                            "network",
                            "pending",
                            "overview",
                            "overview_version",
                            "last_attempt",
                            "snapshot_id",
                        )
                    ),
                }
                self.assertEqual(
                    SearchState(topic=topic).topic,
                    _decode(json.dumps(saved).encode()).state.topic,
                )

    def test_area_provenance_survives_old_and_new_sessions(self):
        claim, generation = "1" * 32, "2" * 32
        county = f"county:{63000}"
        box = "bbox:121.5000000,25.0000000,121.6000000,25.1000000"
        for area, source in (
            (county, None),
            (county, "map"),
            (county, "text"),
            (box, None),
        ):
            with self.subTest(area=area, source=source):
                state = SearchState(browse=True).with_place(
                    area, source=source
                )
                saved = Session(0, state=state, version=1, snapshot_id=claim)
                record = _encode(saved)
                extra = _encode_catalog(saved, claim, generation)
                self.assertNotIn(b"place_source", record)
                self.assertEqual(source is not None, b"place_source" in extra)
                restored = _decode(record)
                self.assertTrue(
                    _restore_catalog(restored, extra, generation.encode())
                )
                self.assertEqual(state, restored.state)
                manual = area == box or source == "map"
                self.assertEqual(manual, restored.state.has_map_area)
                payload = UserTurn(query="Only Kaohsiung City", version=1)
                turn = _upstream_turn(payload, restored, None, None)
                self.assertEqual(
                    source, turn.model_dump()["state"].get("place_source")
                )

    def test_anchor_only_state_restores_from_rollback_bound_catalog_state(
        self,
    ):
        anchor = {"key": "near:67000360", "source": "turn"}
        state = SearchState(topic="公車站牌", place_anchor=anchor)
        claim, generation = "1" * 32, "2" * 32
        committed = Session(
            expires=0, state=state, version=1, snapshot_id=claim
        )
        restored = _decode(_encode(committed))
        self.assertIsNone(restored.state.place_anchor)
        extra = _encode_catalog(committed, claim, generation)
        self.assertTrue(_restore_catalog(restored, extra, generation.encode()))
        self.assertEqual(state, restored.state)

    def test_new_conditions_and_tiff_keep_the_legacy_record_readable(self):
        for fields in (
            {"language": {"include": ["英文"]}},
            {"formats": {"exclude": ["TIFF"]}},
        ):
            with self.subTest(fields=fields):
                state = SearchState.model_validate({"topic": "氣候", **fields})
                session = Session(expires=0, state=state, version=1)
                encoded = _encode(session)
                record = json.loads(encoded)
                self.assertEqual(2, record["schema_version"])
                self.assertEqual(
                    SearchState(topic="氣候"), _decode(encoded).state
                )
                record.update(schema_version=4, state=state.model_dump())
                self.assertEqual(
                    state, _decode(json.dumps(record).encode()).state
                )


class RedisCommandTests(unittest.IsolatedAsyncioTestCase):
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
            for method in (store.read, store._load_turn):
                with self.subTest(method=method.__name__):
                    with self.assertRaises(SessionError) as failure:
                        await method("fixture", None)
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


_OLD_QUESTION = "滯洪池容量或涵洞流量"
_OLD_CHOICE = {"time": {"start": "2024", "end": "2024"}, "format": "CSV"}


class OlderRecordTests(unittest.TestCase):
    """Open the records that contract 21 and older websites stored."""

    def stored(self, **fields):
        session = Session(
            expires=0, state=SearchState(topic="滯洪池"), version=2
        )
        return session, {**json.loads(_encode(session)), **fields}

    def test_an_open_question_is_dropped_and_the_search_stays(self):
        options = {"options": ["滯洪池容量", "涵洞流量"]}
        for fields in (
            {"pending": _OLD_QUESTION},
            {"pending": _OLD_QUESTION, "condition_choices": [_OLD_CHOICE]},
            {
                "schema_version": 3,
                "pending": _OLD_QUESTION,
                "pending_choice": options,
            },
        ):
            with self.subTest(fields=fields):
                session, record = self.stored(**fields)
                self.assertEqual(session, _decode(json.dumps(record).encode()))

    def test_an_unknown_record_asks_the_user_to_start_again(self):
        for fields in (
            {"schema_version": 3},
            {"schema_version": 1},
            {"unknown": True},
        ):
            with self.subTest(fields=fields):
                _, record = self.stored(**fields)
                with self.assertRaises(SessionError) as caught:
                    _decode(json.dumps(record).encode())
                self.assertEqual(
                    (410, "session_expired"),
                    (caught.exception.status, caught.exception.code),
                )

    def test_choices_in_the_turn_metadata_are_dropped(self):
        session, _ = self.stored()
        text = RetrievalText(query="滯洪池")
        stored = {
            "version": 2,
            "condition_choices": [_OLD_CHOICE],
            "retrieval_text": text.model_dump(),
        }
        _restore_metadata(session, json.dumps(stored).encode())
        self.assertEqual(text, session.retrieval_text)

    def test_choices_beside_the_new_conditions_are_dropped(self):
        claim, generation = "1" * 32, "2" * 32
        state = SearchState(topic="滯洪池", language={"include": ["英文"]})
        saved = Session(0, state=state, version=1, snapshot_id=claim)
        extra = json.loads(_encode_catalog(saved, claim, generation))
        extra["condition_choices"] = [_OLD_CHOICE]
        restored = _decode(_encode(saved))
        self.assertTrue(
            _restore_catalog(
                restored, json.dumps(extra).encode(), generation.encode()
            )
        )
        self.assertEqual(state, restored.state)


class Contract14Store(RedisSessions):
    """Exercise the older BFF's Redis keys and strict record format."""

    @staticmethod
    def check_state(raw):
        state = json.loads(raw)["state"]
        if state.keys() & {"publisher", "data_type", "language"}:
            raise SessionError(410, "session_expired")
        if "TIFF" in json.dumps(state.get("formats")):
            raise SessionError(410, "session_expired")

    def _owned(self, raw, owner):
        if raw is not None:
            if json.loads(raw)["schema_version"] not in (2, 3):
                raise SessionError(410, "session_expired")
            self.check_state(raw)
        return super()._owned(raw, owner)

    async def read(self, token, owner):
        return (await self._load(self._key(token), owner))[1]

    async def _load_turn(self, key, owner):
        raw, claim, metadata, attempts, *_ = await self._script(
            _READ_TURN,
            [key, key + ":turn", key + ":metadata", key + ":attempts"],
        )
        session = self._owned(raw, owner)
        if metadata:
            saved = _TurnMetadata.model_validate_json(metadata)
            if saved.version == session.version:
                session.retrieval_text = saved.retrieval_text
        return raw, session, claim, attempts

    async def _update(self, key, raw, value, claim=""):
        record = _encode(value)
        return await self._script(
            _UPDATE,
            [key, key + ":turn", key + ":metadata", key + ":attempts"],
            raw,
            record,
            claim,
            _encode_metadata(value),
        )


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
                        "dataset_id": "00000000-0000-4000-8000-000000000001",
                        "rank": 1,
                        "title": "河川資料",
                        "url": "https://example.test/dataset",
                        "snippet": "資料",
                        "organization_title": "測試",
                        "resource_formats": ["CSV"],
                        "metadata_modified": "2025-01-01",
                        "temporal_coverage": {
                            "start": None,
                            "end": None,
                            "status": "absent",
                        },
                        "resource_context": [],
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
                "snippet": "河川測站監測資料。水位與水質定期更新。" * 105,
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
    def settings(self, root):
        key = root / "edge-key"
        key.write_text("d" * 64)
        key.chmod(0o600)
        password = root / "password"
        password.write_text("f" * 64)
        password.chmod(0o600)
        for filename, value in (
            ("trace-allowance-key", "a" * 64),
            ("trace-deletion-contact", "trace-requests@example.test"),
        ):
            path = root / filename
            path.write_text(value + "\n")
            path.chmod(0o600)
        return replace(
            SETTINGS,
            notice_root=root,
            edge_secret_file=key,
            trace_root=root / "traces",
            session_redis_host="redis.invalid",
            session_redis_password_file=password,
        )

    async def test_verified_owner_keeps_the_redis_admission_key(self):
        with tempfile.TemporaryDirectory() as directory:
            store = _session_store(self.settings(Path(directory)))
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
            store = _session_store(settings)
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
            store = _session_store(settings)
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
                            "notice_version": NOTICE_VERSION,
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
            store = _session_store(settings)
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
        # Both BFFs reach the same Redis data even though they have different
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
            json={"capture": True, "notice_version": NOTICE_VERSION},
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
        tools = first.json()["condition_tools"]
        reconciled = await self.reconcile(token)
        self.assertEqual(tools, reconciled.json()["condition_tools"])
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
        condition_id = first.json()["condition_tools"]["ids"]["time"]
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

    async def test_only_load_more_sends_the_first_search_across_bffs(self):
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
                    ids = first.json()["condition_tools"]["ids"]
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

    async def test_edit_reuses_committed_text_across_bffs_without_a_snapshot(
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
        self.assertEqual(2, record["schema_version"])
        self.assertNotIn("retrieval_text", record)
        self.assertIsNone(record["snapshot_id"])
        self.assertAlmostEqual(
            await redis.pttl(key),
            await redis.pttl(key + ":metadata"),
            delta=1000,
        )
        remove = {
            "op": "remove",
            "id": first.json()["condition_tools"]["ids"]["time"],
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
        self.assertIsNone(await redis.get(key + ":metadata"))

    async def test_switch_rollback_and_replacing_the_old_bff(self):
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
        self.upstream_a.reason = "location_not_supported"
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

    async def test_previous_results_cross_bffs_without_a_reply_snapshot(self):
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

    async def test_contract_14_can_continue_a_session_with_new_conditions(
        self,
    ):
        token, expected = await self.session_with_new_conditions()
        self.assertEqual(
            expected, (await self.store_b.read(token, None)).state
        )
        self.store_class = Contract14Store
        legacy, upstream, legacy_store = self.website("contract-14")
        reply = await legacy.get("/api/session", headers=self.bearer(token))
        self.assertEqual(200, reply.status_code, reply.text)
        reply = await self.turn(legacy, token, 1, "再找一些")
        self.assertEqual(200, reply.status_code, reply.text)
        old_state = upstream.calls[-1]["state"]
        self.assertEqual(expected.time.model_dump(), old_state["time"])
        self.assertEqual(["CSV", "PDF"], old_state["formats"]["include"])
        self.assertFalse(
            old_state.keys() & {"publisher", "data_type", "language"}
        )

        with mock.patch(
            "depositarai.website_backend.redis_sessions.mark_event"
        ) as trace:
            resumed = await self.store_b.read(token, None)
        trace.assert_called_with("rollback_conditions_omitted")
        self.assertEqual(2, resumed.version)
        self.assertEqual(
            (await legacy_store.read(token, None)).state, resumed.state
        )

    async def session_with_new_conditions(self, *, attempt=None):
        token = await self.start(self.a)
        expected = SearchState(
            topic="河川水質",
            time={"start": "2020", "end": "2025"},
            formats={"mode": "all", "include": ["CSV", "PDF", "TIFF"]},
            publisher={"include": ["觀測研究室"]},
            data_type={"exclude": ["影像"]},
            language={"include": ["英文"]},
        )
        turn = self.upstream_a.turn

        async def first_turn(*args, **kwargs):
            reply = await turn(*args, **kwargs)
            return reply.model_copy(
                update={
                    "state": expected,
                    "retrieval_text": RetrievalText(query=expected.topic),
                }
            )

        with mock.patch.object(self.upstream_a, "turn", first_turn):
            reply = await self.turn(self.a, token, 0, attempt=attempt)
        self.assertEqual(200, reply.status_code, reply.text)
        return token, expected

    async def test_rollback_does_not_restore_a_new_search_with_the_same_topic(
        self,
    ):
        token, expected = await self.session_with_new_conditions()
        self.store_class = Contract14Store
        _, _, legacy = self.website("contract-14")
        for version, topic in enumerate(("潮位", expected.topic), 1):
            async with legacy.turn(token, version, None) as session:
                session.state = SearchState(topic=topic)
                session.retrieval_text = RetrievalText(query=topic)
                session.version += 1
        restored = await self.store_b.read(token, None)
        self.assertEqual(3, restored.version)
        self.assertEqual(SearchState(topic=expected.topic), restored.state)

    async def legacy_edit(self, token, client, store, version, group, edit):
        state = await store.read(token, None)
        if edit["op"] != "add":
            edit = {**edit, "id": store.condition_ids(state)[group]}
        reply = await client.post(
            "/api/turn",
            json={"version": version, "edit": edit},
            headers=self.bearer(token),
        )
        self.assertEqual(200, reply.status_code, reply.text)

    async def test_rollback_remove_formats_then_add_csv_drops_all_extras(
        self,
    ):
        token, _ = await self.session_with_new_conditions()
        self.store_class = Contract14Store
        legacy, _, store = self.website("contract-14")
        await self.legacy_edit(
            token, legacy, store, 1, "formats_include", {"op": "remove"}
        )
        await self.legacy_edit(
            token,
            legacy,
            store,
            2,
            "formats_include",
            {
                "op": "add",
                "value": {
                    "group": "formats_include",
                    "mode": "any",
                    "values": ["CSV"],
                },
            },
        )
        restored = await self.assert_legacy_state_wins(token, store, 3)
        self.assertEqual(["CSV"], restored.formats.include)

    async def test_rollback_time_only_edit_drops_all_extras(self):
        token, _ = await self.session_with_new_conditions()
        self.store_class = Contract14Store
        legacy, _, store = self.website("contract-14")
        await self.legacy_edit(
            token,
            legacy,
            store,
            1,
            "time",
            {
                "op": "update",
                "value": {
                    "group": "time",
                    "start_year": 2023,
                    "end_year": 2023,
                },
            },
        )
        restored = await self.assert_legacy_state_wins(token, store, 2)
        self.assertEqual(
            {"start": "2023-01-01", "end": "2023-12-31"},
            restored.time.model_dump(),
        )
        self.assertEqual(["CSV", "PDF"], restored.formats.include)

    async def test_rollback_multiple_topics_even_with_original_visible_state(
        self,
    ):
        token, _ = await self.session_with_new_conditions()
        self.store_class = Contract14Store
        _, _, legacy = self.website("contract-14")
        original = (await legacy.read(token, None)).state
        for version, topic in enumerate(
            ("潮位", "濕地", "雨量", original.topic), 1
        ):
            async with legacy.turn(token, version, None) as session:
                session.state = original.model_copy(update={"topic": topic})
                session.retrieval_text = RetrievalText(query=topic)
                session.version += 1
        self.assertEqual(
            original, await self.assert_legacy_state_wins(token, legacy, 5)
        )

    async def test_rollback_without_edits_restores_all_extras(self):
        token, expected = await self.session_with_new_conditions(
            attempt="a" * 32
        )
        self.store_class = Contract14Store
        client, _, legacy = self.website("contract-14")
        reply = await client.get("/api/session", headers=self.bearer(token))
        self.assertEqual(200, reply.status_code, reply.text)
        self.assertEqual(
            ["CSV", "PDF"],
            (await legacy.read(token, None)).state.formats.include,
        )
        key = self.store_b._key(token)
        _, restored, _, _ = await self.store_b._load_turn(key, None)
        self.assertEqual(expected, restored.state)
        self.assertEqual(
            RetrievalText(query=expected.topic), restored.retrieval_text
        )
        replay = await self.reconcile(token)
        self.assertEqual(200, replay.status_code, replay.text)
        self.assertEqual(
            expected,
            SearchState.model_validate(replay.json()["result"]["state"]),
        )

    async def test_each_rollback_binding_is_required(self):
        for proof in ("generation", "turn", "visible_conditions"):
            with self.subTest(proof=proof):
                token, _ = await self.session_with_new_conditions(
                    attempt="a" * 32
                )
                key = self.store_b._key(token)
                redis = self.store_b.redis
                if proof == "generation":
                    await redis.set(
                        key + ":catalog-generation", b"0" * 32, keepttl=True
                    )
                else:
                    record = json.loads(await redis.get(key))
                    if proof == "turn":
                        record["version"] += 1
                    else:
                        record["state"]["time"] = {
                            "start": "2024",
                            "end": "2024",
                        }
                    await redis.set(key, json.dumps(record), keepttl=True)
                self.store_class = Contract14Store
                _, _, legacy = self.website("contract-14")
                version = 2 if proof == "turn" else 1
                await self.assert_legacy_state_wins(token, legacy, version)
                if version == 1:
                    replay = await self.reconcile(token)
                    self.assert_committed_without_reply(replay)
                self.store_class = RedisSessions

    async def assert_legacy_state_wins(self, token, store, version):
        key = self.store_b._key(token)
        expected = (await store.read(token, None)).state
        restored = await self.store_b.read(token, None)
        self.assertEqual(version, restored.version)
        self.assertEqual(expected, restored.state)
        self.assertIsNone(await self.store_b.redis.get(key + ":catalog"))
        self.assertIsNone(
            await self.store_b.redis.get(key + ":catalog-generation")
        )
        return restored.state

    async def test_reconcile_reads_the_matching_commit_from_another_bff(self):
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
                "condition_tools",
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

    async def test_feedback_is_replaced_across_bffs(self):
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

    async def test_failed_attempts_are_fenced_across_bffs(self):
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

        from depositarai.website_backend.redis_sessions import _SAVE_SNAPSHOT

        token = await self.start(self.a)
        redis = self.store_a.redis
        execute = redis.execute_command

        async def fail_snapshot(*command):
            if command[:2] == ("EVAL", _SAVE_SNAPSHOT):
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
        headers = {**self.bearer(token), "X-Search-Turn": "0:" + "a" * 32}
        self.upstream_a.resume.clear()
        task = asyncio.create_task(self.turn(self.a, token, 0))
        try:
            await asyncio.wait_for(self.upstream_a.entered.wait(), 5)
            response = await self.b.get("/api/session", headers=headers)
            self.problem(response, 429, "busy")
        finally:
            self.upstream_a.resume.set()
            await task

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

    async def test_batch_lookup_reads_a_matching_commit_from_another_bff(self):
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

    async def test_two_bffs_use_the_shared_session_identity_and_expiry(self):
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

    async def test_owner_network_and_turn_limits_are_shared(self):
        a, b = [
            self.backend(owner_capacity=1, network_capacity=1, max_turns=1)
            for _ in range(2)
        ]
        token, _ = await a.open("owner:a", network="example", capture=False)
        self.addAsyncCleanup(a.clear, token, "owner:a", bool)
        for owner, network in (("owner:a", "other"), ("owner:b", "example")):
            with self.assertRaisesRegex(SessionError, "session_capacity"):
                await b.open(owner, network=network, capture=False)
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
                key = self.store_a._key(token)
                sources = key + ":overview-sources"
                self.assertEqual(
                    [1, [1]], json.loads(await self.store_a.redis.get(sources))
                )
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
                self.assertIsNone(await self.store_b.redis.get(sources))

    async def test_overview_sources_follow_the_turn_across_workers(
        self,
    ):
        token = await self.start(self.a)
        key = self.store_a._key(token)
        legacy_request = OverviewRequest(
            query="河川水質 CSV",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=["00000000-0000-4000-8000-000000000001"],
        )
        request = legacy_request.model_copy(update={"confirmed_sources": []})
        async with self.store_a.turn(token, 0, None) as session:
            session.version = session.overview_version = 1
            session.overview = request

        raw = await self.store_a.redis.get(key)
        self.assertEqual(
            legacy_request.model_dump(), json.loads(raw)["overview"]
        )
        async with self.store_b.overview(token, None, 1) as session:
            self.assertEqual(request, session.overview)
            session.overview = None

        self.store_class = Contract14Store
        legacy_store = self.backend()
        async with legacy_store.turn(token, 1, None) as session:
            session.version = session.overview_version = 2
            session.overview = legacy_request
        self.assertIsNotNone(
            await self.store_a.redis.get(key + ":overview-sources")
        )
        # The entry of the earlier turn says nothing about this one.
        async with self.store_b.overview(token, None, 2) as session:
            self.assertEqual(request, session.overview)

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
        tools = response.json()["condition_tools"]
        edit = {"op": "remove", "id": tools["ids"]["time"]}
        updated = await self.edit(self.b, token, edit, "b" * 32)
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(
            ["river water quality"],
            self.upstream_b.calls[-1]["retrieval_text"]["query_en"],
        )
