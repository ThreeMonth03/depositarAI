"""Check that an earlier release can resume a search and its overview."""

import base64
import json
import unittest
import zlib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx

from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.shared.admission import FairQueue
from depositarai.website_backend.overview import Overviews, UserOverview
from depositarai.website_backend.public_reply import browser_turn
from depositarai.website_backend.redis_sessions import (
    RedisSessions,
    _UncertainCommandError,
)
from depositarai.website_backend.session_limits import SNAPSHOT_TTL_SECONDS
from depositarai.website_backend.session_status import session_status
from depositarai.website_backend.sessions import SavedReply, Session
from depositarai.website_backend.sessions import encode_session as _encode
from depositarai.website_backend.trace import SearchTrace
from tests.support.web_support import SETTINGS, FakeUpstream

from .fixtures import Upstream, previous_release


class RedisCommandTests(unittest.IsolatedAsyncioTestCase):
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
        overviews = Overviews(upstream, FairQueue(), mock.Mock(), store)
        reply = await overviews.queue(
            session,
            UserOverview(version=1),
            mock.Mock(),
            latest=mock.AsyncMock(return_value=session),
            include_fields=False,
            client="a" * 64,
            network=None,
        )
        self.assertEqual(200, reply.status_code)
        self.assertEqual("找河川水質 CSV", upstream.overviews[0]["query"])
        self.assertEqual(
            [card["dataset_id"]], upstream.overviews[0]["dataset_ids"]
        )
        self.assertFalse(session.can_overview(1))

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

    async def test_count_snapshot_survives_the_redis_round_trip(self):
        store = RedisSessions("fixture", "fixture")
        self.addAsyncCleanup(store.close)
        claim = "1" * 32
        saved = SavedReply(
            revision="a" * 40,
            result={"catalog_count": True},
            context_used={},
            count_snapshot=("b" * 64, "c" * 64),
        )
        with mock.patch.object(store, "_script") as write:
            await store._save_snapshot("key", saved, claim)
        packed = write.await_args.args[3]
        with mock.patch.object(store, "_call", return_value=packed):
            self.assertEqual(saved, await store._read_snapshot("key", claim))
        assert "catalog_record_id" not in json.loads(zlib.decompress(packed))

    async def test_a_damaged_snapshot_is_no_saved_reply(self):
        store = RedisSessions("fixture", "fixture")
        self.addAsyncCleanup(store.close)
        _, packed = previous_release("2" * 32, {"topic": "water"})
        twice = '{"revision":"a",' + zlib.decompress(packed).decode()[1:]
        for value, saved in (
            (packed, True),
            (packed[:-1], False),
            (packed + packed, False),
            (zlib.compress(twice.encode()), False),
            (zlib.compress(b"[]"), False),
        ):
            with mock.patch.object(store, "_call", return_value=value):
                reply = await store._read_snapshot("key", "1" * 32)
            self.assertEqual(saved, reply is not None)


class OverviewRestoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_failed_or_late_write_gets_one_more_try(self):
        store = RedisSessions("example.test", "fixture")
        self.addAsyncCleanup(store.close)
        saved = Session(
            0,
            version=1,
            overview=OverviewRequest(
                query="找氣候資料",
                catalog_manifest_sha256="b" * 64,
                dataset_ids=["00000000-0000-4000-8000-000000000001"],
            ),
            overview_version=1,
        )
        empty = replace(saved, overview=None)
        later = replace(empty, version=2)
        lost = _UncertainCommandError(503, "session_store_unavailable")
        for reads, writes in (
            ([lost, empty], [1]),
            ([empty, empty], [lost, 1]),
            ([empty, empty], [0, 1]),
            ([empty, empty], [0, 0]),
            ([empty, saved], [lost]),
            ([empty, later], [0]),
        ):
            loaded = [r if r is lost else (b"raw", r) for r in reads]
            with (
                self.subTest(reads=reads, writes=writes),
                mock.patch.object(store, "_load", side_effect=loaded) as load,
                mock.patch.object(
                    store, "_update", side_effect=writes
                ) as update,
            ):
                await store._restore_overview("key", None, saved)
                self.assertEqual(2, load.await_count)
                self.assertEqual(
                    [mock.call("key", b"raw", saved)] * len(writes),
                    update.await_args_list,
                )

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
