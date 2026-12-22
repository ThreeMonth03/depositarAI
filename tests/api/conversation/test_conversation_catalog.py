"""Preserve catalog fields and use preloaded catalog facets in a turn."""

import asyncio
import json
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from search.api.conversation.wire_types import SearchState
from search.api.retrieval.engine import RetrievalEngine
from search.api.shared import catalog
from search.api.shared.stages import STAGE_TRACE_HEADER
from search.catalog.policy import CATALOG_FIELDS
from tests.support.compare_conversation import _outcome_digest
from tests.support.conversation_http import CLOCK, ConversationHTTPCase
from tests.support.dataset_fixtures import IDS, KEY, PLAN
from tests.support.dataset_fixtures import formats as format_state

pytestmark = [pytest.mark.web, pytest.mark.web_common]


class ConversationHTTPTests(ConversationHTTPCase):
    CATALOG_PHRASINGS = (
        "只要海岸研究中心的，排除影像，只要英文或中文資料",
        "潮位觀測，語言中文或英文",
        "潮位觀測，類型影像/文件",
        "潮位觀測附 images 和文件供參考",
        "潮位觀測，語言中文、English",
        "潮位由北岸台、Bay Lab 和潮汐站聯合編製",
        "潮位由北岸台/Bay Lab 聯合編製",
        "北岸台海洋組、Bay Lab 發布的潮位 open data",
        "潮位觀測中文或英文優先",
        "潮位觀測影像/文件皆可參考",
        "不要包含影像/文件",
        "不包含北岸台發布的",
        "別包含中文或 English",
        "非英文資料",
        "去掉 Bay Lab 和潮汐站",
        "not include 中文、英文",
        "without including images",
        "except for documents",
        "別包含 images。只要中文。",
        "去掉 images 和中文資料",
        "不包含中文，另外只要中文",
        "僅限北岸台以外",
        "Bay Lab 以外的",
        "發布者北岸台海洋組除外",
        "資料類型影像之外",
        "type: documents 不算",
        "語言中文不要",
        "僅限 English except",
        "in Japanese excluded",
        "僅限影像、文件以外",
        "找北岸台的歷史沿革",
        "Bay Lab 潮流模式研究",
        "只要影像辨識研究資料",
        "找文件分析方法的資料",
        "只要英文能力測驗資料",
        "《日文潮位圖》相關觀測",
        "語言是社會學的研究主題，找語言不平等的資料",
        "資料類型分類法的研究資料",
        "找日文研究，發布者北岸台",
        "find 影像辨識 data by Bay Lab",
        "北岸台的沿革，類型 文件",
        "中文辨識研究，type: images",
        "Bay Lab 潮流研究的英文版",
        "find 文件管理 data in English",
    )

    def catalog_text_snapshot(self, query, **body):
        self.backend.calls.clear()
        response = self.client.post(
            "/v1/turn",
            headers={
                "Authorization": "Bearer " + KEY,
                STAGE_TRACE_HEADER: "1",
            },
            json={"query": query, "context": CLOCK, **body},
        )
        self.assertEqual(200, response.status_code, response.text)
        value = response.json()
        snapshot = {
            key: value[key]
            for key in ("status", "reason", "plan", "state", "notices")
        }
        snapshot["operations"] = [
            [op, payload]
            for op, payload, _ in self.backend.calls
            if op in ("conversation_plan", "retrieve", "retrieve_lexical")
        ]
        return snapshot

    def test_catalog_text_with_conforming_model_replies_matches_main(self):
        snapshots = []
        # Legacy captures have no condition decisions. Compare the
        # established compiler when there is no budget for recovery.
        with (
            patch("search.api.conversation.engine.MIN_RETRY_S", float("inf")),
            self.mock_planner() as generate,
        ):
            for query in self.CATALOG_PHRASINGS:
                with self.subTest(query=query):
                    plan = {
                        "action": "new_search",
                        "topic": query,
                        "time": "keep",
                        "formats": "keep",
                        "extensions": "keep",
                        "reason": "none",
                    }
                    generate.return_value = {
                        "status": "ok",
                        "visible_output": json.dumps(plan),
                    }
                    snapshots.append(self.catalog_text_snapshot(query))

        # The snapshots were captured on main using the same planner fixture.
        self.assertEqual(
            "5ae3b82740e7a83390cebac2723339696398cfe7502cb3946957e65972a1c3b8",
            _outcome_digest(snapshots),
        )

    def test_worker_retries_invalid_catalog_model_replies_then_degrades(self):
        query = "找衣物回收資料"
        state = SearchState(topic="河口觀測").model_dump()
        for extras in self.catalog_model_extras():
            with self.subTest(extras=extras), self.mock_planner() as generate:
                generate.return_value = {
                    "status": "ok",
                    "visible_output": json.dumps(
                        {
                            "action": "new_search",
                            "topic": "衣物回收",
                            "time": "keep",
                            "formats": "keep",
                            "reason": "none",
                            **extras,
                        }
                    ),
                }
                result = self.catalog_text_snapshot(query, state=state)
                self.assertEqual("degraded", result["status"])
                self.assertEqual("plan_unavailable", result["reason"])
                self.assertIsNone(result["plan"])
                self.assertEqual(
                    SearchState(topic=query).model_dump(), result["state"]
                )
                first, retry, retrieve = result["operations"]
                self.assertEqual("conversation_plan", first[0])
                self.assertEqual("conversation_plan", retry[0])
                self.assertIsNone(first[1]["retry_after"])
                self.assertEqual(
                    "planner_invalid_output", retry[1]["retry_after"]
                )
                self.assertEqual("retrieve", retrieve[0])
                self.assertEqual(query, retrieve[1]["query"])
                self.assertEqual({}, retrieve[1]["conditions"])

    def test_conforming_refinement_keeps_existing_catalog_conditions(self):
        state = SearchState(
            topic="河口觀測",
            publisher=format_state(["北岸台"]),
            data_type=format_state(exclude=["文件"]),
            language=format_state(["中文"]),
        ).model_dump()
        self.backend.plan = {
            **PLAN,
            "action": "refine",
            "topic": None,
        }
        result = self.catalog_text_snapshot("只要法文資料", state=state)
        self.assertEqual("ok", result["status"])
        self.assertEqual(state, result["state"])
        self.assertTrue(set(CATALOG_FIELDS).isdisjoint(result["plan"]))
        operations = dict(result["operations"])
        self.assertTrue(
            set(CATALOG_FIELDS).isdisjoint(
                operations["conversation_plan"]["state"]
            )
        )
        self.assertEqual(
            {name: state[name] for name in CATALOG_FIELDS},
            operations["retrieve"]["conditions"],
        )

    def test_written_book_title_is_a_catalogue_lookup(self):
        query = "《昭和六十五年的海岸踏查》書目在哪裡？"
        self.backend.plan = {
            **PLAN,
            "action": "new_search",
            "topic": "昭和六十五年的海岸踏查",
            "reason": "none",
        }
        self.backend.scope = {"decision": "out_of_scope"}
        value = self.send(query=query).json()
        self.assertEqual(value["status"], "ok", value)
        self.assertIn("昭和六十五年的海岸踏查", value["state"]["topic"])
        self.assertIsNone(value["state"]["time"])
        self.assertIn("公開資料目錄", self.backend.calls[0][1]["query"])
        self.backend.calls.clear()
        self.backend.scope = {"decision": "unsafe"}
        value = self.send(query=query).json()
        self.assertEqual(
            (value["status"], value["reason"]), ("rejected", "unsafe")
        )
        self.assertEqual([op for op, _, _ in self.backend.calls], ["scope"])

    def test_first_search_after_readiness_uses_preloaded_facets(self):
        loaded = False

        def load_bundle(settings):
            nonlocal loaded
            self.assertEqual(self.settings, settings)
            if not loaded:
                sleep(0.15)
                loaded = True
            return {
                dataset_id: {"publisher": ("Bay Lab",)} for dataset_id in IDS
            }

        with patch(
            "search.api.shared.catalog.read_facet_metadata",
            side_effect=load_bundle,
        ) as load:
            client = self.facet_test_client()
            first, cold_seconds = self.facet_search(client)
            _, warm_seconds = self.facet_search(client)
            self.assertLessEqual(cold_seconds - warm_seconds, 0.05)
            load.assert_called_once_with(self.settings)
        self.assertEqual(
            [{"value": "Bay Lab", "count": len(first["cards"])}],
            first["facets"]["publisher"],
        )

    def test_facet_preload_failure_does_not_block_search_or_retry_on_request(
        self,
    ):
        with patch(
            "search.api.shared.catalog.read_facet_metadata",
            side_effect=RuntimeError,
        ) as load:
            client = self.facet_test_client()
            load.assert_called_once_with(self.settings)
            first = client.post(
                "/v1/turn",
                headers={"Authorization": "Bearer " + KEY},
                json={"query": "找氣候資料", "context": CLOCK},
            ).json()
            self.assertEqual("ok", first["status"])
            self.assertTrue(first["search"]["cards"])
            self.assertNotIn("facets", first["search"])
            load.assert_called_once_with(self.settings)

    def test_facet_read_beyond_readiness_deadline_supplies_labels(self):
        release = Event()
        labels = {IDS[0]: {"publisher": ("Bay Lab",)}}

        def read_labels(settings):
            self.assertEqual(self.settings, settings)
            self.assertTrue(release.wait(2))
            return labels

        async def preload():
            engine = RetrievalEngine(self.backend, self.settings)
            task = engine.start_facet_preload()
            try:
                await asyncio.wait_for(engine.preload_facets(), 2)
            finally:
                release.set()
            await asyncio.wait_for(task, 2)
            result = {
                "cards": [{"dataset_id": IDS[0]}],
                "applied_conditions": {},
            }
            engine.add_facets(result)
            self.assertEqual(
                [{"value": "Bay Lab", "count": 1}],
                result.get("facets", {}).get("publisher"),
            )

        with (
            patch("search.api.retrieval.engine.FACET_PRELOAD_SECONDS", 0.01),
            patch.object(
                catalog, "read_facet_metadata", side_effect=read_labels
            ),
        ):
            asyncio.run(preload())

    def test_stalled_facet_read_leaves_startup_and_required_catalog_usable(
        self,
    ):
        entered, release, done = Event(), Event(), Event()
        self.addCleanup(release.set)
        bundle = SimpleNamespace(
            documents=(),
            condition_metadata={
                dataset_id: {"publisher": ("Bay Lab",)} for dataset_id in IDS
            },
        )

        def read_bundle(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                release.wait(31)
            return bundle

        original_load = RetrievalEngine._load_facets

        async def load_facets(engine):
            await original_load(engine)
            done.set()

        backend_call = self.backend.call

        async def check_catalog(operation, payload, timeout):
            if operation == "ready":
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                await asyncio.to_thread(catalog.sealed_bundle, self.settings)
            return await backend_call(operation, payload, timeout)

        catalog.clear()
        self.addCleanup(catalog.clear)
        with (
            patch.object(
                catalog.CatalogBundle, "load", side_effect=read_bundle
            ),
            patch.object(RetrievalEngine, "_load_facets", load_facets),
            patch.object(self.backend, "call", side_effect=check_catalog),
        ):
            try:
                start = monotonic()
                client = self.facet_test_client()
                self.assertLess(monotonic() - start, 30)
                self.assertFalse(done.is_set())
                self.assertEqual([("ready", {}, 25)], self.backend.calls)
                search, _ = self.facet_search(client)
                self.assertTrue(search["cards"])
                self.assertNotIn("facets", search)
            finally:
                release.set()
            self.assertTrue(done.wait(2))
            search, _ = self.facet_search(client)
            self.assertEqual(
                [{"value": "Bay Lab", "count": len(search["cards"])}],
                search["facets"]["publisher"],
            )
