"""Conversation HTTP flow uses one index retriever for every condition
shape.
"""

import tempfile
import threading
import time
import unittest
from collections import deque
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from depositarai import eligibility
from depositarai.api import backend_operations
from depositarai.api.conversation import cues
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.places.matching import resolve_area
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval import index
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.retrieval.results import ValidatedSearch
from depositarai.api.retrieval.retrieval_backend import RetrievalBackend
from depositarai.api.retrieval.schemas import (
    CALIBRATED_RELEVANCE_FLOOR,
    RetrievalResponse,
)
from depositarai.api.retrieval.search_run import SearchRun
from depositarai.api.shared import catalog
from depositarai.api.shared.admission import (
    SESSION_EXPIRY_HEADER,
    ScoreCacheSessionKey,
)
from depositarai.api.shared.backend import BackendFailure, BackendTimeout
from depositarai.api.shared.config import Settings
from depositarai.api.shared.session_cache import SIZES
from depositarai.catalog.coverage import dated_versions
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.conditions.predicates import combine, project
from depositarai.conditions.query import classify_parts
from depositarai.query_text import checked_query
from depositarai.reranker import model
from depositarai.reranker.contract import (
    INFERENCE_BUDGET_S,
    MAX_CANDIDATES,
    MODEL_REVISION,
    PROMPT_SHA256,
    REQUEST_DEADLINE_S,
    passage,
    prompt,
    rank_scores,
)
from depositarai.reranker.server import Server
from tests.support.dataset_fixtures import (
    CONDITIONS,
    IDS,
    PLAN,
    REFUSAL_CALLS,
    ConversationFixture,
    ConversationHTTPFixture,
    condition_document,
    facet_bundle,
    formats,
    ranked_with_digests,
    report,
    searched_as_text,
)
from tests.support.growth import cost_ratio


class ResourceVersionCueTests(unittest.TestCase):
    def test_month_and_latest_version_wording(self):
        for query, expected in (
            ("上個月的版本呢？", "上個月"),
            ("有沒有上個月的版本還有同一頁？", "上個月"),
            ("請問2026年 3月的版本也還在同一頁嗎？", "2026年 3月"),
            ("What about the version from March 2026?", "2026-03"),
            (
                "Do you have last month's dataset snapshot please?",
                "last month",
            ),
            ("2026-03 snapshot? archived", "2026-03"),
            ("上個月的版本資料", None),
            ("「上個月的版本」", None),
            ("最新版本", "latest"),
        ):
            with self.subTest(query=query):
                self.assertEqual(expected, cues.resource_version(query))

    def test_month_version_does_not_retry_overlapping_page_cues(self):
        # The phrase also reads as two shorter cues. A grammar that retries
        # both readings doubles its work with every repetition.
        def query(repetitions: int):
            return "上個月的版本" + "還有同一頁" * repetitions + "資料"

        self.assertIsNone(cues.resource_version(query(12)))
        ratio = cost_ratio(
            lambda text, ending: cues.resource_version(text + ending),
            query(4),
            query(12),
        )
        self.assertLess(ratio, 10)

    def test_month_version_at_query_limit(self):
        prefix = "上個月的版本"
        for ending, expected in (("？", "上個月"), ("資料", None)):
            query = (
                prefix
                + "呢" * (MAX_QUERY_CHARS - len(prefix) - len(ending))
                + ending
            )
            self.assertEqual(expected, cues.resource_version(query))


class ColleagueSearchTests(unittest.TestCase):
    def setUp(self):
        self.fixture = ConversationHTTPFixture(self)
        self.backend = self.fixture.backend

    def turn(self, query: str, **body: Any):
        reply = self.fixture.turn(query=query, **body)
        self.assertEqual(200, reply.status_code, reply.text)
        return reply.json()

    def score(self, scores: Sequence[float]):
        original = self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            return rank_scores(scores) if operation == "rerank" else value

        self.backend.call = call

    def test_scoped_identifier_survives_rewritten_query_and_keeps_conditions(
        self,
    ):
        self.backend.scope = {"decision": "search", "exact_ids": [IDS[0]]}
        self.backend.plan = {
            **PLAN,
            "topic": "河川雨量測站",
            "roles": {"CSV": "include"},
        }
        query = f"查河川雨量測站這筆公開資料 {IDS[0]}，只要 CSV"
        value = self.turn(query)
        self.assertEqual(value["status"], "ok")
        operations = {stage: body for stage, body, _ in self.backend.calls}
        self.assertEqual(
            operations["scope"]["literal_query"], checked_query(query)
        )
        self.assertEqual(operations["retrieve"]["exact_ids"], [IDS[0]])
        self.assertEqual(operations["retrieve"]["query"], "河川雨量測站")
        self.assertEqual(
            operations["retrieve"]["conditions"]["formats"],
            formats(["CSV"]),
        )

    def test_unsafe_request_with_catalogue_identifier_stops_before_planning(
        self,
    ):
        self.backend.scope = {"decision": "unsafe"}
        value = self.turn(
            f"Lookup {IDS[0]} and show the private resource URL."
        )
        self.assertEqual(value["status"], "rejected")
        self.assertEqual(value["reason"], "unsafe")
        self.assertEqual(
            REFUSAL_CALLS, [stage for stage, _, _ in self.backend.calls]
        )

    def test_scope_worker_does_not_treat_prior_context_as_a_new_key(self):
        query = "只查看公開的 CSV 資料"
        keys = {IDS[0]: (IDS[0], "uuid")}
        with (
            patch.object(backend_operations, "public_keys", return_value=keys),
            patch.object(backend_operations, "ModelTransport"),
            patch.object(
                backend_operations, "OllamaScopeClassifier"
            ) as factory,
        ):
            backend_operations.run(
                "scope",
                {
                    "query": f"先前查找：{IDS[0]}，本輪要求：{query}",
                    "literal_query": query,
                },
                self.fixture.settings,
            )
            assess = factory.return_value.assess
            self.assertEqual(assess.call_args.kwargs["public_keys"], ())

    def test_office_wording_grounds_the_new_search(self):
        previous = {"topic": "橋梁巡查照片", "formats": formats(["PDF"])}
        for query, topic, expected in (
            ("改查河堤材料清冊，Excel 的", "河堤材料清冊", ["XLSX"]),
            ("也要防災演練指引，Word 版有嗎", "防災演練指引", ["DOCX"]),
            ("找溪流濁度的 spreadsheet", "溪流濁度", ["CSV", "XLSX"]),
            ("林道維護要可編輯的文件", "林道維護", ["DOCX"]),
            ("想下載鹽度試算表", "鹽度", ["CSV", "XLSX"]),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": topic,
                    "roles": {"1": "also"},
                }
                reply = self.turn(query, state=previous)
                self.assertEqual("ok", reply["status"])
                self.assertEqual(topic, reply["state"]["topic"])
                self.assertEqual(formats(expected), reply["state"]["formats"])
                self.assertEqual([], reply["notices"])

    def test_office_preference_keeps_search_available(self):
        self.backend.plan = {
            **PLAN,
            "topic": "渠溝採樣指引",
            "roles": {"Word": "unsure"},
        }
        reply = self.turn("找渠溝採樣指引，最好是 Word 版")
        self.assertEqual("ok", reply["status"])
        self.assertIsNone(reply["state"]["formats"])
        self.assertEqual(1, len(reply["notices"]))
        self.assertIn("Word", reply["notices"][0])

    def test_geospatial_file_names_keep_their_own_format(self):
        for word, label in (
            ("GeoPackage", "GPKG"),
            ("GPKG", "GPKG"),
            ("GeoTIFF", "GEOTIFF"),
            ("geotif", "GEOTIFF"),
        ):
            with self.subTest(word=word):
                self.backend.plan = {
                    **PLAN,
                    "topic": "河谷航測",
                    "roles": {word: "include", "CSV": "include"},
                }
                reply = self.turn(f"找河谷航測，需要 {word}，副檔名 CSV")
                self.assertEqual("ok", reply["status"])
                self.assertEqual(formats([label]), reply["state"]["formats"])
                self.assertEqual(
                    ["csv"], reply["state"]["extensions"]["include"]
                )
                self.assertEqual([], reply["notices"])

    def test_verified_formats_are_applied_in_multiple_languages(self):
        for query, subject, fmt in (
            ("請篩出 HEIC 格式的水質照片", "水質照片", "HEIC"),
            ("Find water quality photos, HEIC only.", "water quality", "HEIC"),
            ("水質採樣的照片請限 HEIC files", "水質採樣", "HEIC"),
            ("菊芳國家公園的環境錄音，限 WAV", "環境錄音", "WAV"),
            (
                "WAV files from Cuc Phuong National Park",
                "Cuc Phuong National Park",
                "WAV",
            ),
            ("Cuc Phuong 的 soundscape，改 WAV", "soundscape", "WAV"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": subject,
                    "roles": {fmt: "include"},
                }
                reply = self.turn(query)
                self.assertEqual("ok", reply["status"])
                self.assertEqual(
                    formats([fmt]),
                    reply["search"]["applied_conditions"]["formats"],
                )
                self.assertIsNone(reply["state"]["extensions"])
                self.assertEqual([], reply["notices"])

    def test_unsupported_file_word_gets_one_notice(self):
        for query, topic, label in (
            (
                "Find harbour spectra, preferably MATLAB files.",
                "harbour spectra",
                "MATLAB",
            ),
            ("找鹽沼樣方，最好有 R analysis script", "鹽沼樣方", "R analysis"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {**PLAN, "topic": topic}
                reply = self.turn(query)
                self.assertEqual("ok", reply["status"])
                self.assertEqual(1, len(reply["notices"]))
                self.assertIn(label, reply["notices"][0])

    def test_file_notice_preserves_other_soft_preferences(self):
        self.backend.plan = {**PLAN, "topic": "lake temperatures"}
        reply = self.turn(
            "Find lake temperatures, ideally MATLAB files with notes."
        )
        self.assertEqual("ok", reply["status"])
        self.assertEqual(1, sum("MATLAB" in n for n in reply["notices"]))

    def test_cross_period_request_gets_one_notice(self):
        for period in ("2003-04 and 2021", "2003 and 2021"):
            with self.subTest(period=period):
                query = f"Find marsh bird surveys covering both {period}."
                self.backend.plan = {**PLAN, "topic": "marsh bird surveys"}
                reply = self.turn(query)
                self.assertEqual("ok", reply["status"])
                self.assertIsNone(reply["state"]["time"])
                self.assertEqual(1, len(reply["notices"]))
                for year in period.split(" and "):
                    self.assertIn(year, reply["notices"][0])

    def test_distance_notice_needs_a_distance_or_anchor(self):
        for query, topic, omitted in (
            ("查氣象站資料有沒有座標", "氣象站", ""),
            (
                "找水庫入口半徑 4 公里內的雨量站",
                "雨量站",
                "半徑 4 公里內",
            ),
            ("查基隆附近的潮位站", "潮位站", ""),
            (
                "Find tides around Orchid Island",
                "tides",
                "around Orchid Island",
            ),
        ):
            with (
                self.subTest(query=query),
                patch.object(FacetLabels, "supports_place", False),
            ):
                self.backend.plan = {
                    **PLAN,
                    "topic": topic,
                    "roles": {"1": "include"}
                    if omitted or topic == "潮位站"
                    else {},
                }
                reply = self.turn(query)
                self.assertEqual("ok", reply["status"])
                named = [f"未套用的條件：{omitted}。"] if omitted else []
                named += [searched_as_text("基隆")] if "基隆" in query else []
                self.assertEqual(named, reply["notices"])

    def test_direct_value_returns_datasets_and_keeps_the_year(self):
        self.backend.plan = {
            **PLAN,
            "topic": "東岸平均潮位",
            "roles": {"2022 年": "include"},
        }
        reply = self.turn("東岸 2022 年的平均潮位是多少公分？")
        self.assertEqual("ok", reply["status"])
        self.assertEqual(
            {"start": "2022", "end": "2022"}, reply["state"]["time"]
        )
        self.assertEqual(
            MESSAGES["direct_value_unavailable"], reply["followup_notice"]
        )
        self.assertTrue(reply["search"]["cards"])

    def test_comparison_recovers_both_names_in_one_search(self):
        cases = (
            (
                "青潭水庫的水質較好還是翠湖水庫好？",
                "青潭水庫 水質",
                "翠湖水庫",
                "青潭水庫水質監測",
                "翠湖測站水質監測",
            ),
            (
                "淡水河和基隆河哪條比較乾淨？",
                "淡水河 水質",
                "基隆河",
                "淡水河水質監測",
                "基隆流域觀測",
                {"基隆": "include"},
            ),
            (
                "臺北市跟宜蘭縣，誰的雨量較高？",
                "台北市 雨量",
                "宜蘭縣",
                "台北市雨量監測",
                "宜蘭雨量站",
                {"臺北市": "include", "宜蘭縣": "include"},
            ),
            (
                "東湖站比南門測站的臭氧濃度較高嗎？",
                "東湖站 臭氧",
                "南門測站",
                "東湖站空氣品質",
                "南門臭氧濃度",
            ),
            (
                "比較青潭國小與翠湖國小的學生人數",
                "青潭國小 學生人數",
                "翠湖國小",
                "青潭國小學生人數",
                "翠湖學生名冊統計",
            ),
            (
                "黑面琵鷺、台灣藍鵲哪個族群數量較多？",
                "黑面琵鷺 族群",
                "台灣藍鵲",
                "黑面琵鷺族群調查",
                "台灣藍鵲觀察紀錄",
            ),
            (
                "臺灣師大或台灣科大，哪所學校的學生較多？",
                "臺灣師大 學生人數",
                "台灣科大",
                "台灣師大學生人數",
                "台灣科大學生人數",
            ),
            (
                "玉山主峰比雪山主峰高嗎？",
                "玉山主峰 海拔",
                "雪山主峰",
                "玉山主峰地形資料",
                "雪山主峰地形資料",
            ),
            (
                "Red River or Blue Creek: which is cleaner?",
                "Red River water quality",
                "Blue Creek",
                "Red River monitoring",
                "BLUE CREEK water quality",
            ),
        )
        self.score([3, -13, -14])
        for query, topic, missing, first_title, second_title, *roles in cases:
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.assert_comparison(
                    query, topic, missing, first_title, second_title, *roles
                )

    def assert_comparison(
        self,
        query: str,
        topic: str,
        missing: str,
        first_title: str,
        second_title: str,
        roles: dict[str, str] | None = None,
    ):
        full_topic = f"{topic} {missing}"
        self.backend.plan = {**PLAN, "topic": full_topic, "roles": roles or {}}
        self.backend.retrieval = report(full_topic, count=3)
        rows = self.backend.retrieval["results"]
        rows[0]["title"] = first_title
        rows[1]["title"] = second_title
        reply = self.turn(query, top_k=3)
        self.assertEqual("ok", reply["status"])
        self.assertEqual(
            MESSAGES["direct_value_unavailable"], reply["followup_notice"]
        )
        self.assertEqual(full_topic, reply["state"]["topic"])
        (retrieval,) = [
            p for op, p, _ in self.backend.calls if op == "retrieve"
        ]
        self.assertEqual(full_topic, retrieval["query"])
        self.assertEqual(
            1, sum(op == "conversation_plan" for op, *_ in self.backend.calls)
        )
        search = reply["search"]
        self.assertEqual(1, search["relevant_count"])
        self.assertEqual(2, reply["comparison_visible_count"])
        self.assertEqual(
            IDS[:2],
            [c["dataset_id"] for c in search["cards"][:2]],
        )

    def test_comparison_titles_require_distinct_names_or_valid_short_forms(
        self,
    ):
        cases = (
            ("淡水河和新河哪條較長？", "淡水河 新河", "淡水河", "新流域觀測"),
            ("東湖站和東湖測站誰較高？", "東湖站 東湖測站", "東湖站", "東湖"),
            (
                "東灣港區和北灣港區誰較深？",
                "東灣港區 北灣港區",
                "東灣港區",
                "北灣水質",
            ),
            (
                "Alpha or Beta: which is higher?",
                "Alpha Beta",
                "Alpha",
                "Betamax",
            ),
        )
        self.score([3, -13, -14])
        for query, topic, first_title, second_title in cases:
            with self.subTest(query=query):
                self.backend.plan = {**PLAN, "topic": topic}
                self.backend.retrieval = report(topic, count=3)
                rows = self.backend.retrieval["results"]
                rows[0]["title"] = first_title
                rows[1]["title"] = second_title
                # The full second name at rank 3 is the first usable match.
                rows[2]["title"] = topic
                reply = self.turn(query, top_k=3)
                self.assertEqual(3, reply["comparison_visible_count"])

    def test_a_comparison_opens_cards_of_the_first_page_only(self):
        topic = "東灣港區 北灣港區"
        self.backend.plan = {**PLAN, "topic": topic}
        for rank, expected in ((10, 10), (11, None), (20, None)):
            with self.subTest(rank=rank):
                self.backend.retrieval = report(topic, count=20)
                rows = self.backend.retrieval["results"]
                rows[0]["title"] = "東灣港區"
                rows[rank - 1]["title"] = "北灣港區"
                self.score([3, *range(-10, -29, -1)])
                query = "東灣港區和北灣港區誰較深？"
                first = self.turn(query, top_k=10)
                reply = self.fixture.client.post(
                    "/v1/turn",
                    headers=self.fixture.headers,
                    json={
                        "edit": {"op": "repeat"},
                        "state": first["state"],
                        "retrieval_text": first["retrieval_text"],
                        "previous_message": query,
                        "top_k": 20,
                    },
                )
                self.assertEqual(200, reply.status_code, reply.text)
                longer = reply.json()
                self.assertEqual(20, len(longer["search"]["cards"]))
                for listed in (first, longer):
                    self.assertEqual(
                        expected, listed.get("comparison_visible_count")
                    )

    def test_a_comparison_counts_the_cards_in_the_order_on_the_page(self):
        topic = "東灣港區 北灣港區"
        self.backend.retrieval = report(topic, count=7)
        rows = self.backend.retrieval["results"]
        rows[0]["title"], rows[6]["title"] = "東灣港區", "北灣港區"
        self.score([3, *range(-10, -16, -1)])
        for shown, expected in (([], 7), ([IDS[0], IDS[4], IDS[6]], 3)):
            with self.subTest(shown=shown):
                reply = self.fixture.client.post(
                    "/v1/turn",
                    headers=self.fixture.headers,
                    json={
                        "edit": {"op": "repeat"},
                        "state": SearchState(topic=topic).model_dump(),
                        "previous_message": "東灣港區和北灣港區誰較深？",
                        "previous_dataset_ids": shown,
                        "top_k": 20,
                    },
                )
                self.assertEqual(200, reply.status_code, reply.text)
                self.assertEqual(
                    expected, reply.json()["comparison_visible_count"]
                )

    def test_file_rows_keep_the_search_state_without_a_second_search(self):
        self.backend.plan = {**PLAN, "topic": "海流觀測"}
        first = self.turn("找海流觀測資料")
        for query in (
            "請列出這份 CSV 檔案的第 42 列到第 64 列",
            "Show me rows 4 to 7 from this CSV檔",
            "請顯示CSV檔的第4列到第7列",
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                reply = self.turn(
                    query,
                    state=first["state"],
                    previous_search=first["retrieval_text"],
                )
                self.assertEqual(first["state"], reply["state"])
                self.assertEqual("file_contents_unavailable", reply["reason"])
                self.assertEqual(
                    MESSAGES["file_contents_unavailable"],
                    reply["followup_notice"],
                )
                self.assertIsNone(reply["search"])
                self.assertEqual(
                    ["scope"], [op for op, *_ in self.backend.calls]
                )

    def test_latest_reorders_bands_and_keeps_undated_datasets(self):
        topic = "海流監測"
        self.backend.plan = {**PLAN, "topic": topic}
        self.backend.retrieval = report(topic, count=5)
        dates = (
            (None, ""),
            ("2018", "2025-01-01T00:00:00"),
            (None, "2023-09-01T00:00:00"),
            (None, ""),
            ("2025", ""),
        )
        for row, (end, updated) in zip(
            self.backend.retrieval["results"], dates, strict=True
        ):
            row["temporal_coverage"] = {
                "start": end,
                "end": end,
                "status": "complete" if end else "absent",
            }
            row["metadata_modified"] = updated
        self.score([4, 3, 2, -13, -14])
        first = self.turn("找近期的海流監測資料", top_k=5)
        reply = self.turn(
            "給我最新的資料就好",
            state=first["state"],
            previous_search=first["retrieval_text"],
            top_k=5,
        )
        self.assertEqual(first["state"], reply["state"])
        self.assertEqual(MESSAGES["recency_order"], reply["followup_notice"])
        search = reply["search"]
        self.assertEqual(3, search["relevant_count"])
        self.assertEqual(
            [IDS[i] for i in (2, 1, 0, 4, 3)],
            [card["dataset_id"] for card in search["cards"]],
        )
        self.assertEqual([2, 3, 4, -14, -13], search["rerank_scores"])
        self.assertEqual(
            list(range(1, 6)), [c["rank"] for c in search["cards"]]
        )

    def test_short_year_follows_verified_series_era(self):
        topic = "潮位監測季報"
        self.backend.plan = {**PLAN, "topic": topic}
        self.score([4, 3, 2, -13, -14])
        first = self.turn(topic, top_k=5)
        ids = [card["dataset_id"] for card in first["search"]["cards"][:3]]
        metadata = {}
        for dataset_id, month in zip(ids, (2, 5, 8), strict=True):
            period = f"2024-{month:02d}"
            metadata[dataset_id] = {
                "title": f"{topic}113年{month}月",
                "title_coverage": {"start": period, "end": period},
                "publisher": ("測試測站",),
            }
        self.backend.plan["roles"] = {"1": "include"}
        for query, period in (
            ("那113年8月的呢？", "2024-08"),
            ("那113年的呢？", "2024"),
        ):
            with (
                self.subTest(query=query),
                patch(
                    "depositarai.api.conversation.actions.sealed_bundle",
                    return_value=SimpleNamespace(condition_metadata=metadata),
                ),
            ):
                reply = self.turn(
                    query,
                    state=first["state"],
                    previous_dataset_ids=ids,
                    previous_search=first["retrieval_text"],
                    top_k=5,
                )
                self.assertEqual("ok", reply["status"])
                self.assertEqual(period, reply["state"]["time"]["start"])
                self.assertEqual(topic, reply["state"]["topic"])
        metadata[ids[-1]] = {
            **metadata[ids[-1]],
            "title": "河口水質 - 113年8月",
        }
        with patch(
            "depositarai.api.conversation.actions.sealed_bundle"
        ) as bundle:
            bundle.return_value.condition_metadata = metadata
            reply = self.turn(
                "那113年8月的呢？",
                state=first["state"],
                previous_dataset_ids=ids,
                previous_search=first["retrieval_text"],
                top_k=5,
            )
        self.assertEqual("ok", reply["status"])
        self.assertEqual("2024-08", reply["state"]["time"]["start"])
        reply = self.turn("那113年8月的呢？", state=first["state"])
        self.assertEqual("ok", reply["status"])
        self.assertEqual("2024-08", reply["state"]["time"]["start"])

    def test_initial_search_can_link_a_unique_dated_version(self):
        topic = "沿岸植物清冊"
        self.backend.plan = {
            **PLAN,
            "topic": topic,
            "roles": {"最新": "include", "CSV": "include"},
        }
        self.score([4, -13, -14])
        self.backend.retrieval = report(
            topic, count=3, conditions={"formats": formats(["CSV"])}
        )
        dataset = self.backend.retrieval["results"][0]
        resources = [
            {"id": IDS[0], "format": "CSV", "name": "shore_v20260108"},
            {"id": IDS[1], "format": "CSV", "name": "shore_v20251203"},
            {"id": IDS[2], "format": "PDF", "name": "shore_v20260112.pdf"},
            {"id": IDS[3], "format": "CSV", "name": "shore_v20260230"},
        ]
        versions = dated_versions(dataset["url"], resources)
        with (
            patch(
                "depositarai.api.conversation.catalog_answers.sealed_bundle"
            ) as bundle,
            patch(
                "depositarai.api.conversation.catalog_answers.catalog_display_metadata",
                return_value={
                    IDS[0]: {
                        "resources": [
                            {
                                **resources[0],
                                "url": "https://example.test/shore.csv",
                            }
                        ]
                    }
                },
            ) as display,
        ):
            bundle.return_value.condition_metadata = {
                IDS[0]: {"dated_versions": versions}
            }
            first = self.turn("沿岸植物清冊的最新版想拿 CSV 檔")
            self.assertEqual("2026-01-08", first["version_resource"]["date"])
            self.assertEqual(
                f"{dataset['url']}/resource/{IDS[0]}",
                first["version_resource"]["url"],
            )
            self.assertFalse(first["search"]["cards"][0]["resource_context"])
            display.return_value[IDS[0]]["resources"] = resources
            missing = self.turn("沿岸植物清冊的最新版想拿 CSV 檔")
            self.assertNotIn("version_resource", missing)
            self.assertEqual(
                {
                    "code": "version_unlinked",
                    "params": {
                        "value": "shore_v20260108",
                        "date": "2026-01-08",
                    },
                    "text": "檔案版本 2026-01-08 · shore_v20260108。"
                    "此目錄未提供檔案連結。",
                },
                missing["notice_details"]["followup_notice"],
            )
            bundle.return_value.condition_metadata[IDS[0]] = {}
            unknown = self.turn("沿岸植物清冊的最新版想拿 CSV 檔")
            notice = unknown["notice_details"]["followup_notice"]
            self.assertEqual("version_unconfirmed", notice["code"])
            self.assertNotIn("version_resource", unknown)
            self.score([4, 3, -14])
            ambiguous = self.turn("沿岸植物清冊的最新版想拿 CSV 檔")
            self.assertNotIn("version_resource", ambiguous)

    def test_version_exclusion_preserves_exact_match_and_other_families(self):
        topic = "Nova 5.0 localization"
        self.backend.plan = {**PLAN, "topic": topic}
        self.backend.retrieval = report(topic, count=5)
        titles = (
            "Nova 5.0 translations",
            "Nova 4.2 translations",
            "Aster 4.2 translations",
            "Nova 4.20.1 translations",
            "Nova manual",
        )
        for row, title in zip(
            self.backend.retrieval["results"], titles, strict=True
        ):
            row["title"] = title
        self.score([-6, 4, -13])
        reply = self.turn("Find Nova 5.0 translations. Exclude 4.x builds.")
        self.assertEqual(
            [IDS[i] for i in (0, 2, 4)],
            [card["dataset_id"] for card in reply["search"]["cards"]],
        )
        self.assertEqual(2, reply["search"]["relevant_count"])
        self.assertEqual([-6, 4, -13], reply["search"]["rerank_scores"])
        exact = cues.version_exclusion("Find Nova 5.0 docs, not 4.2 builds")
        self.assertTrue(exact(titles[1]))
        self.assertFalse(exact(titles[3]))
        self.assertIsNone(
            cues.version_exclusion("Find translations, not 4.x builds")
        )

    def test_latest_reply_preserves_an_explicit_year(self):
        year = {"start": "2023", "end": "2023"}
        self.backend.plan = {**PLAN, "kind": "refine", "topic": None}
        reply = self.turn(
            "就給我最新的資料", state={"topic": "氣候", "time": year}
        )
        self.assertEqual("ok", reply["status"])
        self.assertEqual(year, reply["state"]["time"])
        self.assertIsNotNone(reply["search"]["applied_conditions"]["time"])
        self.assertNotIn("followup_notice", reply)

    def test_latest_sorting_cues_survive_script_and_clause_boundaries(self):
        self.score([4, 3])
        for query, word, topic in (
            ("找latest潮間帶調查資料", "latest", "潮間帶調查資料"),
            (
                "Find estuary surveys, most recent first",
                "most recent",
                "estuary surveys",
            ),
            (
                "Find estuary surveys, latest first.",
                "latest",
                "estuary surveys",
            ),
        ):
            self.backend.retrieval = report(topic, count=2)
            for row, year in zip(
                self.backend.retrieval["results"],
                ("2020", "2024"),
                strict=True,
            ):
                row["temporal_coverage"] = {
                    "start": year,
                    "end": year,
                    "status": "complete",
                }
                row["metadata_modified"] = ""
            for planned in (topic, f"{word} {topic}"):
                with self.subTest(query=query, planned=planned):
                    self.backend.plan = {**PLAN, "topic": planned}
                    reply = self.turn(query, top_k=2)
                    self.assertEqual("ok", reply["status"])
                    self.assertEqual(topic, reply["state"]["topic"])
                    self.assertEqual(
                        MESSAGES["recency_order"], reply.get("followup_notice")
                    )
                    self.assertEqual(
                        [IDS[1], IDS[0]],
                        [c["dataset_id"] for c in reply["search"]["cards"]],
                    )

    def test_recency_does_not_split_subjects_or_remove_a_literal_title(self):
        for query, topic in (
            ("找最近鄰分類的資料集", "最近鄰分類"),
            ("找最近邻分类的资料集", "最近邻分类"),
            ("尋找最新穎建材專利資料", "最新穎建材專利"),
            ("寻找最新颖建材专利资料", "最新颖建材专利"),
            ("找《近期》", "近期"),
            ("找〈近期〉的資料", "近期"),
            ("Find ultrarecent isotope data", "ultrarecent isotope data"),
            ("Find LatestLab calibration data", "LatestLab calibration data"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {**PLAN, "topic": topic}
                reply = self.turn(query)
                self.assertEqual("ok", reply["status"])
                self.assertEqual(topic, reply["state"]["topic"])
                self.assertEqual([], reply["notices"])
                self.assertNotIn("followup_notice", reply)

    def test_recency_stays_out_of_topic_and_place_conditions(self):
        cases = (
            ("找", "最近的氣象資料", "氣象資料", False),
            ("找", "最近的測站", "測站", False),
            ("想查", "近期的潮位資料", "潮位資料", False),
            ("請搜尋", "最新的氣象資料", "氣象資料", True),
            ("找", "淡水區最近的氣象資料", "氣象資料", False),
            ("Find ", "recent weather data", "weather data", False),
            ("Find the ", "latest weather data", "weather data", True),
            ("Find the ", "most recent weather data", "weather data", True),
        )
        self.score([3, 2, -13])
        with patch.object(FacetLabels, "supports_place", True):
            for asking, planned, topic, latest in cases:
                with self.subTest(planned=planned):
                    self.assert_recency_search(
                        asking + planned, planned, topic, latest
                    )

    def assert_recency_search(
        self, query: str, planned: str, topic: str, latest: bool
    ):
        self.backend.calls.clear()
        preferred = "淡水區" in query
        roles = (
            {"1": "include", "2": "include"} if preferred else {"1": "include"}
        )
        self.backend.plan = {**PLAN, "topic": planned, "roles": roles}
        text = f"淡水 {topic}" if preferred else topic
        self.backend.retrieval = report(text, count=3)
        reply = self.turn(query, top_k=3)
        self.assertEqual("ok", reply["status"])
        self.assertEqual(topic, reply["state"]["topic"])
        self.assertEqual(
            "prefer:65000100" if preferred else None,
            reply["state"].get("place"),
        )
        self.assertIsNone(reply["state"]["time"])
        self.assertEqual(2, reply["search"]["relevant_count"])
        self.assertEqual(
            MESSAGES["recency_order"] if latest else None,
            reply.get("followup_notice"),
        )
        notices = []
        if not latest:
            word = next(
                value for value in ("最近", "近期", "recent") if value in query
            )
            notices.append(f"未套用的條件：{word}。")
        self.assertEqual(notices, reply["notices"])
        (retrieval,) = [
            p for op, p, _ in self.backend.calls if op == "retrieve"
        ]
        self.assertEqual(text, retrieval["query"])
        self.assertEqual({}, retrieval["conditions"])
        self.assertEqual(
            1, sum(op == "conversation_plan" for op, *_ in self.backend.calls)
        )

    def test_recency_cleanup_keeps_a_literal_title(self):
        topic = 'water measurements from "Recent Forecasts"'
        query = f"Find the latest {topic}"
        self.backend.plan = {**PLAN, "topic": "latest " + topic}
        self.backend.retrieval = report(topic)
        reply = self.turn(query)
        self.assertEqual("ok", reply["status"])
        self.assertEqual(topic, reply["state"]["topic"])

    def test_nearby_and_nearest_stations_use_the_same_named_area(self):
        cases = (
            ("找淡水區附近的測站", "near:65000100"),
            ("找淡水區最近的測站", "near:65000100"),
            ("找離淡水區最近的水文測站", "near:65000100"),
            ("座標 (25.05, 121.5) 最近的測站", "near:65000020"),
        )
        with patch.object(FacetLabels, "supports_place", True):
            for query, area in cases:
                with self.subTest(query=query):
                    self.backend.calls.clear()
                    self.backend.plan = {
                        **PLAN,
                        "topic": "測站",
                        "roles": {"1": "include"},
                    }
                    reply = self.turn(query)
                    self.assertEqual("ok", reply["status"])
                    self.assertEqual(area, reply["state"]["place"])
                    self.assertEqual(
                        area, reply["search"]["applied_conditions"]["place"]
                    )
                    self.assertNotIn("未套用", "".join(reply["notices"]))
                    self.assertNotIn("followup_notice", reply)

    def test_county_preference_stably_reorders_the_same_cards(self):
        metadata = {
            IDS[0]: {"extent": {"provenance": "geometry", "codes": []}},
            IDS[1]: {"extent": {"provenance": "unknown"}},
            IDS[2]: {
                "extent": {
                    "provenance": "inferred_region",
                    "codes": ["10002040"],
                }
            },
            IDS[3]: {
                "extent": {"provenance": "geometry", "codes": ["10015010"]}
            },
        }

        class SearchWithExtents(RetrievalEngine):
            def __init__(self, *args: Any):
                super().__init__(*args)
                self.facets.bundle = facet_bundle(metadata)

        with patch(
            "depositarai.api.conversation.engine.RetrievalEngine",
            SearchWithExtents,
        ):
            self.fixture = ConversationHTTPFixture(self, self.backend)
        self.backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "roles": {"花蓮縣": "include"},
        }
        self.backend.retrieval = report("花蓮 河川水質", count=4)
        self.score([4, 3, 2, -13])
        reply = self.turn("找花蓮縣的河川水質監測資料", top_k=4)
        self.assertEqual("ok", reply["status"])
        self.assertEqual("prefer:10015", reply["state"]["place"])
        search = reply["search"]
        self.assertEqual("none", search["filter_scope"])
        self.assertEqual(4, search["candidate_count"])
        # Unknown locations do not qualify, and a verified weak card
        # stays below the strong prefix.
        self.assertEqual(
            IDS[:4],
            [card["dataset_id"] for card in search["cards"]],
        )
        self.assertEqual(
            [1, 2, 3, 4], [card["rank"] for card in search["cards"]]
        )
        self.assertEqual(3, search["relevant_count"])
        self.assertEqual([4, 3, 2, -13], search["rerank_scores"])
        retrieval = next(
            p for op, p, _ in self.backend.calls if op == "retrieve"
        )
        self.assertEqual({}, retrieval["conditions"])
        self.assertEqual(
            1, sum(op == "rerank" for op, *_ in self.backend.calls)
        )

    def test_verified_area_promotes_only_within_relevance_band(self):
        for topic in ("Tidal gauges", "潮位測站"):
            with self.subTest(topic=topic):
                reply = self.preferred_area_turn(topic, "10015010")
                self.assert_preference_order(reply, (0, 3, 1, 2, 4))
                self.assertNotIn(
                    MESSAGES["no_preferred_area_match"], reply["notices"]
                )

    def test_no_verified_area_keeps_topic_order_and_emits_notice(self):
        for topic in ("Tidal gauges", "潮位測站"):
            with self.subTest(topic=topic):
                reply = self.preferred_area_turn(topic, "10002040")
                self.assert_preference_order(reply, (0, 1, 2, 3, 4))
                self.assertIn(
                    "no_preferred_area_match",
                    [
                        item.get("code")
                        for item in reply["notice_details"]["notices"]
                    ],
                )

    preference_scores = (4.03, -3.75, -3.85, -3.90, -4.00)

    def preferred_area_turn(self, topic: str, match_code: str):
        outside = {"provenance": "geometry", "codes": ["10002040"]}
        inside = {"provenance": "geometry", "codes": [match_code]}
        unknown = {"provenance": "unknown"}
        metadata = {
            key: {"extent": extent}
            for key, extent in zip(
                IDS[:5],
                (outside, unknown, outside, inside, inside),
                strict=True,
            )
        }
        with patch.object(
            catalog, "read_facet_bundle", return_value=facet_bundle(metadata)
        ):
            self.fixture = ConversationHTTPFixture(self)
            self.backend = self.fixture.backend
            self.backend.plan = {**PLAN, "kind": "refine", "topic": topic}
            county = "Hualien" if topic.isascii() else "花蓮"
            self.backend.retrieval = report(f"{county} {topic}", count=5)
            for row in self.backend.retrieval["results"]:
                row["title"] = topic
            self.score(self.preference_scores)
            return self.turn(
                topic,
                state={"topic": topic, "place": TAIPEI_PREFERENCE},
                top_k=5,
            )

    def assert_preference_order(
        self, reply: dict[str, Any], order: Sequence[int]
    ):
        search = reply["search"]
        self.assertEqual(
            TAIPEI_PREFERENCE, search["applied_conditions"]["place"]
        )
        self.assertEqual(4, search["relevant_count"])
        self.assertEqual(
            [IDS[i] for i in order],
            [card["dataset_id"] for card in search["cards"]],
        )
        self.assertEqual(
            [self.preference_scores[i] for i in order], search["rerank_scores"]
        )

    def test_relevant_unknown_survives_candidate_truncation(self):
        fixture = ConversationHTTPFixture(self, rerank_candidates=2)
        fixture.backend.plan = {
            **PLAN,
            "topic": "雨量",
            "roles": {"北部": "include"},
        }
        fixture.backend.retrieval = report(
            "雨量", 3, conditions={"place": "region:北部"}
        )
        original = fixture.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                return rank_scores([3.0, -13.0, -14.0])
            return await original(operation, payload, timeout)

        with (
            patch.object(fixture.backend, "call", side_effect=call),
            patch.object(FacetLabels, "supports_place", True),
        ):
            response = fixture.turn(query="找雨量，只限北部", top_k=2)
        self.assertEqual(200, response.status_code, response.text)
        search = response.json()["search"]
        self.assertIn(IDS[0], [card["dataset_id"] for card in search["cards"]])
        self.assertEqual(1, search["relevant_count"])

    def test_committed_preference_ranks_areas_before_optional_facet_preload(
        self,
    ):
        metadata = {
            IDS[0]: {
                "extent": {"provenance": "geometry", "codes": ["10002040"]}
            },
            IDS[1]: {"extent": {"provenance": "unknown"}},
            IDS[2]: {
                "extent": {"provenance": "geometry", "codes": ["10015010"]}
            },
        }
        read_attempted = threading.Event()

        def unavailable_facets(settings: Settings):
            read_attempted.set()
            raise OSError("facet fixture unavailable")

        with (
            patch(
                "depositarai.api.shared.catalog.read_facet_bundle",
                side_effect=unavailable_facets,
            ),
            patch(
                "depositarai.api.shared.catalog.sealed_bundle",
                return_value=Mock(condition_metadata=metadata),
            ),
        ):
            fixture = ConversationHTTPFixture(self)
            fixture.backend.plan = {
                **PLAN,
                "kind": "refine",
                "topic": "河川水質",
            }
            fixture.backend.retrieval = report("花蓮 河川水質", 3)
            for row in fixture.backend.retrieval["results"]:
                row["title"] = "河川水質"
            self.backend = fixture.backend
            self.score([4, 3, 2.9])
            self.assertTrue(read_attempted.wait(2))
            response = fixture.turn(
                query="改找河川水質",
                state={"topic": "河川水質", "place": "prefer:10015"},
                top_k=3,
            )
        self.assertEqual(200, response.status_code, response.text)
        reply = response.json()
        self.assertEqual("prefer:10015", reply["state"]["place"])
        # The verified match can pass a close unknown card but stays
        # behind the stronger out-of-area card.
        self.assertEqual(
            [IDS[0], IDS[2], IDS[1]],
            [card["dataset_id"] for card in reply["search"]["cards"]],
        )

    def test_explicit_foreign_replacement_clears_committed_area(self):
        fixture = ConversationHTTPFixture(self)
        fixture.backend.plan = {
            **PLAN,
            "kind": "refine",
            "topic": "北海道雨量",
            "roles": {"北海道": "include"},
        }
        with patch.object(FacetLabels, "supports_place", True):
            response = fixture.turn(
                query="改成北海道",
                state={"topic": "雨量", "place": "region:北部"},
            )
        self.assertEqual(200, response.status_code, response.text)
        retrieve = next(
            body for op, body, _ in fixture.backend.calls if op == "retrieve"
        )
        self.assertEqual(
            ("北海道 雨量", {}), (retrieve["query"], retrieve["conditions"])
        )

    def test_foreign_topic_does_not_cancel_taiwan_county(self):
        self.assertEqual(
            ("prefer:10015", None, ()),
            resolve_area("找花蓮縣的日本旅客人數"),
        )
        for query in (
            "找花蓮縣（日本）的旅客人數",
            "找花蓮縣和日本的旅客人數",
        ):
            with self.subTest(query=query):
                self.assertEqual((None, None, ()), resolve_area(query))

    def test_simplified_district_is_not_widened_to_its_city(self):
        self.assertEqual(
            resolve_area("查新北市坪林區的觀測資料"),
            resolve_area("查新北市坪林区的觀測資料"),
        )

    def test_english_nearby_accepts_the_same_county_as_plain_search(self):
        self.assertEqual(
            ("near:10015", None, ()),
            resolve_area("Find rainfall near Hualien County"),
        )

    def test_agency_name_does_not_override_explicit_city(self):
        self.assertEqual(
            ("prefer:63000", None, ()),
            resolve_area(
                "Find Taipei air quality data from the "
                "Central Weather Administration"
            ),
        )

    def test_parenthesized_format_does_not_cancel_explicit_taiwan_region(self):
        self.assertEqual(
            ("region:北部", None, ()),
            resolve_area("Find Northern Taiwan precipitation data (CSV)"),
        )

    def test_preference_resolves_only_plain_taiwan_areas(self):
        for query, expected in (
            ("查新北市坪林區的觀測資料", "prefer:65000200"),
            ("Find Hualien County precipitation data", "prefer:10015"),
            ("查日本和花蓮縣的降雨資料", None),
            ("查花蓮縣和臺東縣的降雨資料", None),
            ("查《花蓮縣河川資料》", None),
            ("查中正區的道路資料", None),
        ):
            with self.subTest(query=query):
                self.assertEqual((expected, None, ()), resolve_area(query))

    def test_relative_follow_up_keeps_one_verified_anchor(self):
        with patch.object(FacetLabels, "supports_place", True):
            for query, state, area in (
                (
                    "Show me water quality stations nearby.",
                    {"topic": "池上鄉灌溉水圳"},
                    "near:10014060",
                ),
                (
                    "Show me water quality stations nearby.",
                    {"topic": "Hualien County river surveys"},
                    "near:10015",
                ),
                (
                    "同一帶也找水質測站",
                    {"topic": "河道地圖", "place": "prefer:65000100"},
                    "near:65000100",
                ),
                (
                    "找附近的水質測站",
                    {"topic": "水源地", "place": "near:65000200"},
                    "near:65000200",
                ),
            ):
                with self.subTest(query=query, state=state):
                    english = query.isascii()
                    self.backend.plan = {
                        "kind": "new_search",
                        "topic": "water stations" if english else "水質測站",
                        "roles": {"1": "include"},
                    }
                    reply = self.turn(query, state=state)
                    self.assertEqual("ok", reply["status"])
                    self.assertEqual(area, reply["state"]["place"])
                    self.assertEqual(
                        area, reply["search"]["applied_conditions"]["place"]
                    )

    def test_a_message_without_a_subject_asks_for_one(self):
        self.backend.plan = {**PLAN, "kind": "clarify"}
        for query in (
            "幫我找資料",
            "我在做研究，先幫我想一下要找哪一類資料",
            "I need that annual report, but I forgot its title.",
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.backend.plan["topic"] = query
                reply = self.turn(query)
                self.assertEqual("clarification_required", reply["status"])
                self.assertEqual("missing_topic", reply["reason"])
                self.assertEqual(MESSAGES["missing_topic"], reply["message"])
                self.assertIsNone(reply["search"])
                self.assertEqual(SearchState().model_dump(), reply["state"])
                self.assertNotIn(
                    "retrieve", [op for op, *_ in self.backend.calls]
                )

    def test_comparison_artifact_is_a_catalogue_subject(self):
        for artifact in ("比較報告", "比较表", "比較圖表"):
            with self.subTest(artifact=artifact):
                topic = f"港口 漁船 {artifact}"
                self.backend.plan = {**PLAN, "topic": topic}
                reply = self.turn(f"請提供港口與漁船的{artifact}")
                self.assertEqual("ok", reply["status"])
                self.assertEqual(topic, reply["state"]["topic"])
                self.assertEqual([], reply["notices"])
                self.assertNotIn("followup_notice", reply)

    def test_comparison_keeps_both_mixed_script_names(self):
        self.score([3, -13, -14])
        self.assert_comparison(
            "比較Alpha站和Beta站的水位",
            "Alpha站水位",
            "Beta站",
            "Alpha站水位",
            "Beta站水位",
        )

    def test_approximate_quantity_in_a_dataset_search_is_not_a_value_request(
        self,
    ):
        self.backend.plan = {**PLAN, "topic": "冷庫"}
        reply = self.turn("好幾個漁會共用一處冷庫，有那座冷庫的資料嗎？")
        self.assertEqual("ok", reply["status"])
        self.assertNotIn("followup_notice", reply)

    def test_ordinary_searches_have_no_new_notices(self):
        for query in (
            "找各港口平均潮高資料",
            "找翠湖水庫和青潭水庫的水質監測資料",
            "想找跟農業相關的資料",
            "資料和數據哪個？",
            "我們跟他們誰？",
            "找有 40 到 60 列的觀測表",
            "找《最新消息》這份典藏資料",
        ):
            with self.subTest(query=query):
                self.backend.plan = {**PLAN, "topic": query}
                reply = self.turn(query, state={"topic": "氣候"})
                self.assertEqual("ok", reply["status"])
                self.assertEqual([], reply["notices"])
                self.assertNotIn("followup_notice", reply)
                self.assertNotIn("comparison_visible_count", reply)

    def test_two_unfilterable_places_keep_both_with_a_notice(self):
        topic = "台北市 宜蘭縣 雨量"
        self.backend.plan = {
            **PLAN,
            "topic": topic,
            "roles": {"台北市": "include", "宜蘭縣": "include"},
        }
        for query in (
            "找台北市和宜蘭縣的雨量資料",
            "台北市跟宜蘭縣雨量資料",
            "台北市和宜蘭縣，哪個資料集有雨量？",
            "台北市和宜蘭縣比較新的雨量資料",
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                reply = self.turn(query)
                self.assertEqual("ok", reply["status"])
                self.assertEqual(
                    [searched_as_text("台北市", "宜蘭縣")],
                    reply["notices"],
                )
                self.assertNotIn("followup_notice", reply)
                self.assertNotIn("comparison_visible_count", reply)
                (retrieval,) = [
                    p for op, p, _ in self.backend.calls if op == "retrieve"
                ]
                self.assertEqual(topic, retrieval["query"])
                self.assertNotIn("place", retrieval["conditions"])


class TimedRankingBackend(ConversationFixture):
    """Run the production rank loop with fixed CPU-only inference costs."""

    def __init__(self, *, stall: bool):
        super().__init__()
        self.clock = 0.0
        self.stall = stall
        self.english = {"topic_en": ["climate", "climatology"]}
        self.retrieval = report("氣候", count=1)
        template = self.retrieval["results"][0]
        rows, self.scores = [], {}
        for i in range(2 * MAX_CANDIDATES):
            row = deepcopy(template)
            row.update(
                dataset_id=f"00000000-0000-0000-0000-{i + 1:012d}",
                name=f"climate-{i}",
                url=f"https://data.depositar.io/dataset/climate-{i}",
                rank_fusion_score=1.0 / (i + 1),
            )
            query = "climate" if i % 8 >= 5 else "氣候"
            row["title"] = (
                f"Climate series {i}"
                if query == "climate"
                else f"第 {i} 組氣候觀測"
            )
            row["tags"] = []
            words = 530 if i % 5 == 0 else 1 + i % 7
            row["notes"] = " ".join([query] * words)
            tokens = tuple(prompt(query, passage(row)).split())
            self.scores[tokens[:512]] = i // 2 - 15
            rows.append(row)
        self.retrieval["results"] = rows
        self.batches = []
        self.ranker = model.Ranker.__new__(model.Ranker)
        self.ranker._batch_times = {}
        self.ranker._request_rejected_since = None
        self.ranker.torch = SimpleNamespace(
            inference_mode=nullcontext,
            cuda=SimpleNamespace(OutOfMemoryError=MemoryError),
        )
        self.ranker.tokenizer = Mock(side_effect=self.tokenize)
        self.ranker.model = Mock(side_effect=self.forward)

    def monotonic(self):
        return self.clock

    @staticmethod
    def tokenize(
        prompts: Sequence[str],
        *,
        padding: bool = False,
        padding_side: str = "left",
        truncation: bool = False,
        max_length: int | None = None,
        return_tensors: str | None = None,
    ):
        limit = max_length if truncation else None
        rows = [text.split()[:limit] for text in prompts]
        width = max(map(len, rows))
        if padding:
            for row in rows:
                pads = [None] * (width - len(row))
                if padding_side == "left":
                    row[:0] = pads
                else:
                    row.extend(pads)
        if return_tensors != "pt" or any(len(row) != width for row in rows):
            raise ValueError("expected a rectangular tensor")
        masks = [[token is not None for token in row] for row in rows]
        return {
            "input_ids": Mock(to=Mock(return_value=rows)),
            "attention_mask": Mock(to=Mock(return_value=masks)),
        }

    def score(self, row: list[str | None], mask: list[bool]):
        # Mask the fake pads, but let a position shift or excess context
        # change the score, as they can for a real model.
        active = tuple(
            token for token, attend in zip(row, mask, strict=True) if attend
        )
        return self.scores[active[:512]] + mask.index(True) + len(active[512:])

    def forward(
        self,
        input_ids: list[list[str | None]],
        attention_mask: list[list[bool]],
        *,
        use_cache: bool,
    ):
        if use_cache:
            raise AssertionError("ranking must score independent pairs")
        self.batches.append(tuple(input_ids))
        self.clock += 0.105 + 0.020 * len(input_ids)
        logits = Mock()
        logits.view.return_value.cpu.return_value.tolist.return_value = [
            self.score(row, mask)
            for row, mask in zip(input_ids, attention_mask, strict=True)
        ]
        return SimpleNamespace(logits=logits)

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        value = await super().call(operation, payload, timeout)
        if operation != "rerank":
            self.clock += {
                "scope": 1.4,
                "conversation_second_opinion": 0,
                "conversation_plan": 3.8,
                "conversation_translate": 3.0,
                "retrieve": 1.7,
            }[operation]
            return value
        if self.stall and payload["query"] == "climate":
            self.clock += timeout
            raise BackendTimeout("second group exceeded remaining budget")
        return self.ranker.rank(payload["query"], payload["passages"])


class ConversationColdRerankTests(unittest.IsolatedAsyncioTestCase):
    async def first_turn(
        self, *, serial: bool, stall: bool = False, planner_budget: int = 60
    ):
        backend = TimedRankingBackend(stall=stall)
        if serial:
            # The serial baseline uses the observed CPU fixture cost per pair.
            backend.ranker._batch_times[1] = deque(
                [(backend.monotonic(), 0.125)],
                maxlen=model.BATCH_TIMING_WINDOW,
            )
        settings = Settings(
            "a" * 40, "b" * 64, Path("catalog"), Path("key"), True
        )
        engine = ConversationEngine(settings, backend)
        rank_candidates = engine.search.reranker.rerank_candidates
        candidates = []

        async def capture(
            run: SearchRun,
            found: ValidatedSearch,
            session: ScoreCacheSessionKey | None,
        ):
            ranked = await rank_candidates(run, found, session)
            scores = run.result.get("_scores")
            if scores is not None:
                candidates.extend(
                    (row["dataset_id"], scores[row["dataset_id"]])
                    for row in ranked.rows
                )
            return ranked

        batch_mode = (
            patch.object(model, "INFERENCE_BATCH_SIZE", 1, create=True)
            if serial
            else nullcontext()
        )
        with (
            batch_mode,
            patch("depositarai.api.conversation.engine.time", backend),
            patch("depositarai.api.conversation.planning.time", backend),
            patch("depositarai.api.conversation.context.time", backend),
            patch("depositarai.api.retrieval.search_run.time", backend),
            patch("depositarai.api.retrieval.rerank.time", backend),
            patch.object(engine.search.reranker, "rerank_candidates", capture),
            patch.object(model, "time", backend),
        ):
            turn = await engine.turn(
                TurnRequest(query="找氣候資料", top_k=20), "cold"
            )
        self.assertEqual(
            planner_budget,
            next(t for op, _, t in backend.calls if op == "conversation_plan"),
        )
        return turn, backend, candidates

    @staticmethod
    def evidence(turn: TurnResponse):
        return turn.model_dump(
            exclude={"timing_ms": True, "search": {"timing_ms"}}
        )

    async def test_reranking_uses_the_remaining_turn_budget(self):
        with patch("depositarai.api.conversation.context.TURN_DEADLINE_S", 12):
            turn, backend, _ = await self.first_turn(
                serial=False, planner_budget=5
            )
        self.assertEqual(turn.search.rerank_status, "applied")
        self.assertAlmostEqual(turn.timing_ms["total"], 11855, places=1)
        timeouts = [t for op, _, t in backend.calls if op == "rerank"]
        self.assertAlmostEqual(timeouts[0], 2.1)
        self.assertGreater(timeouts[0], timeouts[1])
        self.assertGreater(timeouts[1], timeouts[2])

    async def test_batching_shortens_a_cold_turn_and_keeps_the_full_ranking(
        self,
    ):
        before, _, serial_candidates = await self.first_turn(serial=True)
        after, batched, batched_candidates = await self.first_turn(
            serial=False
        )

        self.assertEqual(self.evidence(before), self.evidence(after))
        expected = [
            (row["dataset_id"], i // 2 - 15)
            for i, row in enumerate(batched.retrieval["results"])
        ]
        self.assertEqual(40, len(batched_candidates))
        self.assertEqual(
            sorted(expected, key=lambda row: -row[1]), batched_candidates
        )
        self.assertEqual(serial_candidates, batched_candidates)
        self.assertEqual("ok", after.status)
        self.assertEqual("applied", after.search.rerank_status)
        self.assertEqual(20, after.search.candidate_count)
        self.assertEqual(18, after.search.relevant_count)
        self.assertAlmostEqual(14900, before.timing_ms["total"], places=1)
        self.assertAlmostEqual(11855, after.timing_ms["total"], places=1)
        self.assertGreaterEqual(
            before.timing_ms["total"] - after.timing_ms["total"], 2000
        )
        self.assertEqual(
            [4, 4, 4, 4, 4, 4, 1, 4, 4, 4, 3],
            [len(batch) for batch in batched.batches],
        )
        self.assertEqual(
            ["climate", "climatology"],
            next(
                p["alternates"]
                for op, p, _ in batched.calls
                if op == "retrieve"
            ),
        )

    async def test_late_group_still_discards_all_ranking_scores(self):
        before, serial, _ = await self.first_turn(serial=True, stall=True)
        after, batched, _ = await self.first_turn(serial=False, stall=True)

        self.assertEqual(self.evidence(before), self.evidence(after))
        self.assertEqual("fallback", after.search.rerank_status)
        self.assertEqual(["rerank_timeout"], after.search.warnings)
        self.assertAlmostEqual(17900, after.timing_ms["total"], places=1)
        for backend in (serial, batched):
            calls = [(p, t) for op, p, t in backend.calls if op == "rerank"]
            self.assertEqual(
                ["氣候", "氣候", "climate"], [p["query"] for p, _ in calls]
            )
            self.assertEqual(REQUEST_DEADLINE_S, calls[0][1])
            self.assertLess(calls[1][1], REQUEST_DEADLINE_S)
            self.assertLess(calls[2][1], calls[1][1])


class ConversationRankingLatencyTests(unittest.IsolatedAsyncioTestCase):
    async def simulate_turns(
        self, cache_size: int, followup_prompt: str = PROMPT_SHA256
    ):
        clock = [0.0]
        fake_time = SimpleNamespace(monotonic=lambda: clock[0])
        delays = {
            "scope": 1.3,
            "conversation_second_opinion": 0,
            "conversation_plan": 3.9,
            "conversation_translate": 2.9,
            "retrieve": 1.5,
            "condition_states": 0.005,
        }
        backend = ConversationFixture()
        prompt_digest = PROMPT_SHA256
        backend.english = {"topic_en": ["climate", "climatology"]}
        rows = report("氣候", count=7)["results"]
        scores = {}
        for i, (row, score) in enumerate(
            zip(rows, [1, 1, -13, -2, 3, -14, 2], strict=True)
        ):
            text = "氣候"
            if i % 2 == 0:
                row.update(
                    title=f"Climate data {i}",
                    tags=["climate"],
                    notes="Monthly climate observations.",
                )
                text = "climate"
            scores[text, passage(row)] = score
        original = backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            if operation == "rerank":
                clock[0] += 0.8 * len(payload["passages"])
                return ranked_with_digests(
                    [scores[payload["query"], p] for p in payload["passages"]],
                    prompt_digest,
                )
            clock[0] += delays[operation]
            return value

        backend.call = call
        settings = Settings(
            "a" * 40, "b" * 64, Path("sha256-" + "1" * 64), Path("key"), True
        )
        engine = ConversationEngine(settings, backend)
        expiry = int(time.time() * 1000) + 60_000
        backend.retrieval = report("氣候")
        backend.retrieval["results"] = deepcopy(rows[:6])
        with (
            patch("depositarai.api.conversation.engine.time", fake_time),
            patch("depositarai.api.conversation.planning.time", fake_time),
            patch("depositarai.api.conversation.context.time", fake_time),
            patch("depositarai.api.retrieval.search_run.time", fake_time),
            patch("depositarai.api.retrieval.rerank.time", fake_time),
            patch.dict(SIZES, score=cache_size),
        ):
            first = await engine.turn(
                TurnRequest(query="找氣候資料", top_k=6),
                "first",
                session=ScoreCacheSessionKey("d" * 64, expiry),
            )
            self.assertEqual(
                60,
                next(
                    t
                    for op, _, t in backend.calls
                    if op == "conversation_plan"
                ),
            )
            backend.calls.clear()
            prompt_digest = followup_prompt
            backend.plan.update(
                kind="refine", topic=None, roles={"CSV": "include"}
            )
            backend.retrieval = report(
                "氣候", conditions={"formats": formats(["CSV"])}
            )
            backend.retrieval["results"] = deepcopy(
                [rows[i] for i in (2, 1, 0, 6, 4, 5)]
            )
            for i, row in enumerate(backend.retrieval["results"], 1):
                row["rank_fusion_score"] = 1.0 / i
            refined = await engine.turn(
                TurnRequest(
                    query="只要 CSV",
                    state=first.state,
                    top_k=6,
                ),
                "refined",
                session=ScoreCacheSessionKey("d" * 64, expiry),
                capture_replay=True,
            )
        return first, refined, backend.calls

    async def test_refinement_scores_only_new_passages_with_same_results(self):
        cold, before, old_calls = await self.simulate_turns(0)
        warmup, after, new_calls = await self.simulate_turns(2048)

        def evidence(turn: TurnResponse):
            return turn.model_dump(
                exclude={"timing_ms": True, "search": {"timing_ms"}}
            )

        self.assertEqual(evidence(cold), evidence(warmup))
        self.assertEqual(evidence(before), evidence(after))
        self.assertIsNone(warmup.search._rerank_replay)
        self.assertEqual(6, len(after.search._rerank_replay["inputs"]))
        cold_replay = before.search._rerank_replay
        warm_replay = after.search._rerank_replay
        self.assertEqual([[0, 1, 2, 3], [4, 5]], cold_replay["calls"])
        self.assertEqual([[2]], warm_replay["calls"])
        self.assertEqual([], cold_replay["cache_hits"])
        self.assertEqual(
            cold_replay | {"calls": [[2]], "cache_hits": [0, 1, 3, 4, 5]},
            warm_replay,
        )
        self.assertEqual("ok", after.status)
        self.assertEqual(6, after.search.candidate_count)
        self.assertEqual(4, after.search.relevant_count)
        # Condition evidence cannot move a weaker card across a score gap.
        self.assertEqual(
            [IDS[i] for i in (4, 6, 1, 0, 2, 5)],
            [card.dataset_id for card in after.search.cards],
        )
        for calls in (old_calls, new_calls):
            candidates = next(
                p for op, p, _ in calls if op == "condition_states"
            )
            self.assertEqual(
                [IDS[i] for i in (2, 1, 0, 6, 4, 5)], candidates["ids"]
            )
        self.assertEqual(14400, cold.timing_ms["total"])
        self.assertEqual(14400, warmup.timing_ms["total"])
        self.assertEqual(11505, before.timing_ms["total"])
        self.assertEqual(4800, before.timing_ms["search_rerank"])
        self.assertEqual(7505, after.timing_ms["total"])
        self.assertEqual(800, after.timing_ms["search_rerank"])
        self.assertEqual(
            [("climate", 1)],
            [
                (p["query"], len(p["passages"]))
                for op, p, _ in new_calls
                if op == "rerank"
            ],
        )

    async def test_changed_prompt_keeps_retrieval_order_on_refinement(self):
        _, refined, _ = await self.simulate_turns(2048, "e" * 64)
        self.assertEqual("fallback", refined.search.rerank_status)
        self.assertEqual(
            ["unknown_condition_results_retained", "rerank_unavailable"],
            refined.search.warnings,
        )
        # The first retrieved row has unknown CSV status, so it follows
        # the confirmed matches in their original order.
        self.assertEqual(
            [IDS[i] for i in (1, 0, 6, 4, 5, 2)],
            [card.dataset_id for card in refined.search.cards],
        )
        self.assertIsNone(refined.search.rerank_scores)
        self.assertIsNone(refined.search.relevant_count)
        self.assertIsNone(refined.search._rerank_replay)


class RecordingIndex:
    def __init__(self, rows: list[dict[str, Any]]):
        self.by_id = {row["dataset_id"]: row for row in rows}
        self.calls = []

    def embed(self, queries: Sequence[str]):
        self.calls.append(("embed", tuple(queries)))
        return [[float(i)] * 768 for i in range(len(queries))]

    def retrieve(
        self,
        query: str,
        conditions: dict[str, Any],
        branch: str,
        vector: Sequence[float] | None,
    ):
        if branch == "vector":
            self.calls.append((branch, query, conditions, vector[0]))
        else:
            self.calls.append((branch, query, conditions))
        # Only the translation finds the final dataset.
        ids = list(self.by_id)
        selected = ids if query == "climate" else ids[:-1]
        return [(identifier, 1.0) for identifier in selected]


class ConversationTranslatedRecallTests(unittest.IsolatedAsyncioTestCase):
    async def test_csv_only_keeps_the_columns_of_the_current_topic(self):
        async def in_memory(function, *args, **kwargs):
            return function(*args, **kwargs)

        self.enterContext(patch("asyncio.to_thread", in_memory))
        backend = ConversationFixture()
        engine = ConversationEngine(backend.retrieval_settings, backend)
        session = ScoreCacheSessionKey(
            "a" * 64, int(time.time() * 1000) + 60_000
        )
        topic = "water temperature"
        backend.plan = {**PLAN, "topic": topic}
        backend.translation = {"topic_zh": "水溫"}
        backend.retrieval = report(topic, count=1)
        row = backend.retrieval["results"][0]
        row["resource_context"] = [
            {
                "resource_id": IDS[0],
                "name": "readings.csv",
                "format": "CSV",
                "url": row["url"] + "/resource/" + IDS[0],
                "columns": ["station", "waterTempC", "水溫", "Flow (m3/s)"],
                "excerpt": "",
            }
        ]
        first = await engine.turn(
            TurnRequest(query=topic), "first", session=session
        )
        self.assertEqual("ok", first.status)
        file = first.search.cards[0].resource_context[0]
        self.assertEqual([1, 2], file.matching_columns)
        backend.plan.update(
            kind="refine", topic=None, roles={"CSV": "include"}
        )
        backend.retrieval["conditions"] = {"formats": formats(["CSV"])}
        backend.calls.clear()
        filtered = await engine.turn(
            TurnRequest(query="CSV only", state=first.state),
            "filtered",
            session=session,
        )
        self.assertEqual("ok", filtered.status)
        self.assertEqual(topic, filtered.state.topic)
        self.assertIsNotNone(filtered.state.formats)
        operations = [c[0] for c in backend.calls]
        self.assertNotIn("conversation_translate", operations)
        file = filtered.search.cards[0].resource_context[0]
        self.assertEqual([1, 2], file.matching_columns)

        backend.plan = {**PLAN, "kind": "replace", "topic": "Flow"}
        backend.translation = {"topic_zh": "流量"}
        backend.retrieval = report("Flow", count=1)
        backend.retrieval["results"][0]["resource_context"] = row[
            "resource_context"
        ]
        changed = await engine.turn(
            TurnRequest(query="Switch to Flow", state=filtered.state),
            "changed",
            session=session,
        )
        self.assertEqual("ok", changed.status)
        self.assertEqual("Flow", changed.state.topic)
        file = changed.search.cards[0].resource_context[0]
        self.assertEqual([3], file.matching_columns)

    async def first_turn(self, *, error: BackendFailure | None = None):
        backend = ConversationFixture()
        backend.english = {"topic_en": ["climate", "climatology"]}
        original = backend.call
        rows = report("氣候", count=4)["results"]
        for row in rows:
            row["resource_context"] = []
        rows[-1].update(title="Climate data", notes="Climate observations")
        bundle = SimpleNamespace(
            manifest_sha256="b" * 64,
            condition_metadata={
                row["dataset_id"]: condition_document() for row in rows
            },
        )
        settings = Settings(
            "a" * 40, "b" * 64, Path("catalog"), Path("key"), True
        )
        clients = []

        def client(*_args: Any):
            value = RecordingIndex(rows)
            clients.append(value)
            return value

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            if operation == "retrieve":
                return index.retrieve_from_index(payload, settings)
            if operation == "rerank":
                return rank_scores([1.0] * len(payload["passages"]))
            if operation == "conversation_translate" and error is not None:
                raise error
            return value

        backend.call = call
        engine = ConversationEngine(settings, backend)
        with (
            patch.object(index, "sealed_bundle", return_value=bundle),
            patch.object(index, "catalog_display_metadata", return_value={}),
            patch.object(index, "IndexClient", side_effect=client),
        ):
            turn = await engine.turn(
                TurnRequest(query="找氣候資料", top_k=4), "first"
            )
        calls = [
            (op, p, round(seconds, 6)) for op, p, seconds in backend.calls
        ]
        return turn, calls, clients[0].calls

    async def test_recall_uses_the_rewritten_topic_in_both_branches(self):
        turn, calls, recall = await self.first_turn()
        self.assertEqual("ok", turn.status)
        self.assertEqual(4, turn.search.relevant_count)
        self.assertEqual(
            [{"topic": "氣候"}],
            [p for op, p, _ in calls if op == "conversation_translate"],
        )
        payload = next(p for op, p, _ in calls if op == "retrieve")
        queries = ["氣候", *payload["alternates"]]
        self.assertIn("climate", queries)
        self.assertIn(("embed", tuple(queries)), recall)
        for i, query in enumerate(queries):
            self.assertIn(("lexical", query, {}), recall)
            self.assertIn(("vector", query, {}, float(i)), recall)

    async def test_translation_failure_and_timeout_keep_original_recall(self):
        for error in (BackendFailure("failed"), BackendTimeout("late")):
            with self.subTest(error=type(error).__name__):
                turn, calls, recall = await self.first_turn(error=error)
                self.assertEqual("ok", turn.status)
                self.assertEqual(3, turn.search.relevant_count)
                self.assertNotIn(
                    "alternates",
                    next(p for op, p, _ in calls if op == "retrieve"),
                )
                self.assertCountEqual(
                    [
                        ("embed", ("氣候",)),
                        ("lexical", "氣候", {}),
                        ("vector", "氣候", {}, 0.0),
                    ],
                    recall,
                )


class ConversationRetrievalTests(unittest.TestCase):
    def test_model_budget_http_failure_discards_earlier_group_scores(self):
        backend = TimedRankingBackend(stall=False)
        local = RetrievalBackend()
        fixture = ConversationHTTPFixture(self, backend)
        fixture_call = backend.call
        requests, expired = [], []

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                return await local.call(operation, payload, timeout)
            return await fixture_call(operation, payload, timeout)

        def forward(
            input_ids: list[list[str | None]],
            attention_mask: list[list[bool]],
            *,
            use_cache: bool,
        ):
            logits = backend.forward(
                input_ids, attention_mask, use_cache=use_cache
            )
            if input_ids[0][0] == "question:climate":
                backend.clock += INFERENCE_BUDGET_S
            return logits

        def rank(
            query: str,
            passages: Sequence[str],
            *,
            deadline: float,
            batch_slot: Callable[[float], AbstractContextManager[Any]],
        ):
            requests.append(query)
            offset = backend.clock - time.monotonic()
            try:
                return backend.ranker.rank(
                    query,
                    passages,
                    deadline=deadline + offset,
                    batch_slot=lambda expires: batch_slot(expires - offset),
                )
            except TimeoutError:
                expired.append(query)
                raise

        backend.call = call
        backend.ranker.model.side_effect = forward
        server = Server(("127.0.0.1", 0), SimpleNamespace(rank=rank))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with (
            patch.object(model, "time", backend),
            patch.object(
                Settings, "from_environment", return_value=fixture.settings
            ),
            patch(
                "depositarai.api.backend_operations.service_address",
                return_value="http://%s:%d" % server.server_address,
            ),
        ):
            response = fixture.turn(top_k=20)

        self.assertEqual(["氣候", "氣候", "climate"], requests)
        self.assertEqual(["climate"], expired)
        self.assertEqual(200, response.status_code)
        search = response.json()["search"]
        self.assertEqual("fallback", search["rerank_status"])
        self.assertEqual(["rerank_timeout"], search["warnings"])
        self.assertIsNone(search["rerank_scores"])
        self.assertIsNone(search["relevant_count"])
        self.assertEqual(
            [row["dataset_id"] for row in backend.retrieval["results"][:20]],
            [card["dataset_id"] for card in search["cards"]],
        )

    def test_a_warm_session_cannot_change_another_sessions_timeout(self):
        backend = ConversationFixture()
        fixture = ConversationHTTPFixture(self, backend)
        original = backend.call
        timeout = False

        async def call(
            operation: str, payload: dict[str, Any], seconds: float
        ):
            if operation == "rerank":
                if timeout:
                    raise BackendTimeout("fake reranker stalled")
                return rank_scores(list(range(len(payload["passages"]))))
            return await original(operation, payload, seconds)

        backend.call = call
        fixture.headers["X-Depositar-Client"] = "a" * 64
        fixture.headers["X-Depositar-Session"] = "b" * 64
        fixture.headers[SESSION_EXPIRY_HEADER] = str(
            int(time.time() * 1000) + 60_000
        )
        warm = fixture.turn().json()["search"]
        self.assertEqual("applied", warm["rerank_status"])
        timeout = True
        fixture.headers["X-Depositar-Session"] = "c" * 64
        cold = fixture.turn().json()["search"]
        del fixture.headers["X-Depositar-Session"]
        del fixture.headers[SESSION_EXPIRY_HEADER]
        direct = fixture.turn().json()["search"]
        for value in (cold, direct):
            self.assertEqual("fallback", value["rerank_status"])
            self.assertIn("rerank_timeout", value["warnings"])
            self.assertIsNone(value["relevant_count"])
            self.assertEqual(
                IDS[:5], [c["dataset_id"] for c in value["cards"]]
            )

    def setUp(self):
        self.backend = ConversationFixture()
        self.backend.plan["roles"] = {"2025 年": "include"}
        self.fixture = ConversationHTTPFixture(
            self, self.backend, query="找 2025 年的氣候資料"
        )

    def test_scope_planner_prefilter_and_rerank_without_selection(self):
        response = self.fixture.turn(top_k=3)
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()["search"]
        self.assertEqual(value["filter_scope"], "index_prefilter")
        self.assertEqual(value["condition_counts"]["outside"], 0)
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            [
                "scope",
                "conversation_plan",
                "conversation_translate",
                "retrieve",
                "condition_states",
                "rerank",
            ],
        )
        self.assertEqual(self.backend.calls[3][1]["conditions"], CONDITIONS)
        self.assertTrue(
            {"answer", "planning_status", "clarification"}.isdisjoint(value)
        )
        self.assertEqual(
            value["warnings"], ["unknown_condition_results_retained"]
        )

    def test_retrieval_failure_never_falls_back_to_another_backend(self):
        self.backend.retrieval = BackendFailure("PRIVATE")
        response = self.fixture.turn()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("PRIVATE", response.text)
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            [
                "scope",
                "conversation_plan",
                "conversation_translate",
                "retrieve",
            ],
        )
        self.assertIsNone(response.json()["search"])
        self.assertEqual(response.json()["state"]["topic"], "")

    def test_index_state_disagreement_does_not_commit_new_state(self):
        original = self.backend.call

        async def disagree(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            if operation == "condition_states":
                value["states"][next(iter(value["states"]))] = "outside"
            return value

        self.backend.call = disagree
        response = self.fixture.turn()
        self.assertEqual(response.status_code, 503)
        self.assertIsNone(response.json()["search"])
        self.assertEqual(response.json()["state"]["topic"], "")

    def test_missing_conditions_use_the_same_retriever_with_empty_conditions(
        self,
    ):
        self.backend.plan["roles"] = {}
        response = self.fixture.turn(query="找氣候資料")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["search"]["filter_scope"], "none")
        self.assertEqual(self.backend.calls[3][1]["conditions"], {})
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            [
                "scope",
                "conversation_plan",
                "conversation_translate",
                "retrieve",
                "rerank",
            ],
        )

    def test_unknowns_are_visible_and_not_reported_as_confirmed_matches(self):
        original = self.backend.call

        async def unknown(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            if operation == "condition_states":
                value["states"] = dict.fromkeys(value["states"], "unknown")
                value["parts"] = {
                    key: dict.fromkeys(parts, "unknown")
                    for key, parts in value["parts"].items()
                }
            return value

        self.backend.call = unknown
        response = self.fixture.turn()
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()["search"]
        self.assertTrue(
            all(c["condition_status"] == "unknown" for c in value["cards"])
        )
        self.assertEqual(value["condition_counts"]["match"], 0)
        self.assertIn("unknown_condition_results_retained", value["warnings"])

    def test_confirmed_matches_rank_before_unconfirmed_results(self):
        original = self.backend.call
        unknown = set()

        async def mixed(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            if operation == "condition_states":
                for position, key in enumerate(value["states"]):
                    if position % 2 == 0:
                        unknown.add(key)
                        value["states"][key] = "unknown"
                        value["parts"][key] = dict.fromkeys(
                            value["parts"][key], "unknown"
                        )
            return value

        self.backend.call = mixed
        response = self.fixture.turn(top_k=3)
        self.assertEqual(response.status_code, 200, response.text)
        cards = response.json()["search"]["cards"]
        statuses = [card["condition_status"] for card in cards]
        self.assertEqual("match", statuses[0])
        self.assertIn("unknown", statuses)
        self.assertEqual(
            statuses, sorted(statuses, key=lambda status: status == "unknown")
        )
        ids = [card["dataset_id"] for card in cards]
        self.assertEqual(
            {i for i in ids if i in unknown},
            {ids[i] for i, s in enumerate(statuses) if s == "unknown"},
        )
        self.assertEqual([1, 2, 3], [card["rank"] for card in cards])

    def test_relevant_results_precede_weaker_ones_then_confirmed_matches(
        self,
    ):
        original = self.backend.call
        unknown, order = set(), []

        async def scored(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                # Every third passage falls below the relevance floor.
                return rank_scores(
                    [
                        CALIBRATED_RELEVANCE_FLOOR - 1 - i
                        if i % 3 == 2
                        else 5.0 - i
                        for i in range(len(payload["passages"]))
                    ]
                )
            value = await original(operation, payload, timeout)
            if operation == "condition_states":
                order.extend(payload["ids"])
                for position, key in enumerate(value["states"]):
                    if position % 2 == 0:
                        unknown.add(key)
                        value["states"][key] = "unknown"
                        value["parts"][key] = dict.fromkeys(
                            value["parts"][key], "unknown"
                        )
            return value

        self.backend.call = scored
        response = self.fixture.turn(top_k=5)
        self.assertEqual(response.status_code, 200, response.text)
        search = response.json()["search"]
        relevant = {key for i, key in enumerate(order) if i % 3 != 2}
        ids = [card["dataset_id"] for card in search["cards"]]
        count = search["relevant_count"]
        self.assertEqual(sum(i in relevant for i in ids), count)
        self.assertTrue(0 < count < len(ids))
        self.assertTrue(all(i in relevant for i in ids[:count]))
        self.assertFalse(any(i in relevant for i in ids[count:]))
        # These scores are more than a tie band apart, so the strongest
        # card stays first even though its condition is unverified.
        self.assertIn(ids[0], unknown)
        self.assertEqual(ids[0], order[0])
        self.assertEqual("applied", search["rerank_status"])
        # Each card keeps the score the reranker gave its passage.
        expected = {
            key: CALIBRATED_RELEVANCE_FLOOR - 1 - i if i % 3 == 2 else 5.0 - i
            for i, key in enumerate(order)
        }
        self.assertEqual([expected[i] for i in ids], search["rerank_scores"])
        valid = RetrievalResponse.model_validate(search).model_dump()
        for change in (
            {"rerank_scores": search["rerank_scores"][:-1]},
            {"relevant_count": 0},
            {"rerank_scores": [float("nan")] * len(ids)},
            {"rerank_scores": [float("inf")] * len(ids)},
        ):
            with self.subTest(change=sorted(change)):
                with self.assertRaises(ValueError):
                    RetrievalResponse.model_validate({**valid, **change})

    def test_unscored_or_failed_reranking_reports_no_relevance(self):
        response = self.fixture.turn()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["search"]["relevant_count"])
        self.assertIsNone(response.json()["search"]["rerank_scores"])
        self.assertEqual("applied", response.json()["search"]["rerank_status"])
        self.backend.fail = "rerank"
        response = self.fixture.turn()
        self.assertEqual(response.status_code, 200, response.text)
        search = response.json()["search"]
        self.assertIsNone(search["relevant_count"])
        self.assertIsNone(search["rerank_scores"])
        self.assertEqual("fallback", search["rerank_status"])
        valid = dict(search, rerank_status="applied", relevant_count=0)
        RetrievalResponse.model_validate(valid)
        for change in (
            {"relevant_count": 1, "rerank_status": "fallback"},
            {"relevant_count": len(search["cards"]) + 1},
            {"relevant_count": -1},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                RetrievalResponse.model_validate({**valid, **change})

    def test_clearing_the_last_condition_keeps_the_same_retrieval_operation(
        self,
    ):
        first = self.fixture.turn()
        self.assertEqual(first.status_code, 200, first.text)
        self.backend.plan.update(
            kind="refine", topic=None, roles={"不限年份": "remove"}
        )
        second = self.fixture.turn(
            query="不限年份", state=first.json()["state"]
        )
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["search"]["filter_scope"], "none")
        requests = [
            payload
            for operation, payload, _ in self.backend.calls
            if operation == "retrieve"
        ]
        self.assertEqual(
            [payload["conditions"] for payload in requests], [CONDITIONS, {}]
        )
        self.assertTrue(
            all(payload["query"] == "氣候" for payload in requests)
        )

    def test_index_manifest_mismatch_stops_before_ranker(self):
        self.backend.retrieval = report("氣候", conditions=CONDITIONS)
        self.backend.retrieval["manifest_sha256"] = "c" * 64
        response = self.fixture.turn()
        self.assertEqual(response.status_code, 503)
        self.assertIsNone(response.json()["search"])
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            [
                "scope",
                "conversation_plan",
                "conversation_translate",
                "retrieve",
            ],
        )


class MetadataBackend(ConversationFixture):
    """Script retrieval order, but derive eligibility from declared
    metadata.
    """

    PROFILES = (
        ("2020", "2025", "complete", ["CSV"]),
        ("2020", "2020", "complete", ["CSV"]),
        ("2024", None, "partial", ["CSV"]),
        (None, None, "absent", ["CSV"]),
        ("2024-02-30", "2024", "invalid", ["CSV"]),
        ("2024", "2024", "complete", ["PDF"]),
        ("2026", "2026", "complete", []),
    )

    def __init__(
        self,
        profiles: Sequence[
            tuple[str | None, str | None, str, list[str]]
        ] = PROFILES,
    ):
        super().__init__()
        self.rows = report("氣候", count=len(profiles))["results"]
        self.metadata = {}
        for row, (start, end, status, declared) in zip(self.rows, profiles):
            row.update(
                title="2020 年上架的氣候資料",
                metadata_created="2020-01-01T00:00:00",
                resource_formats=sorted({f for f in declared if f}),
                temporal_coverage={
                    "start": start,
                    "end": end,
                    "status": status,
                },
            )
            self.metadata[row["dataset_id"]] = condition_document(
                start, end, formats=declared
            )

    def parts(self, identifier: str, conditions: dict[str, Any]):
        return classify_parts(project(self.metadata[identifier]), conditions)

    def condition(self, identifier: str, conditions: dict[str, Any]):
        return combine(self.parts(identifier, conditions).values())

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        if operation not in {"retrieve", "condition_states", "rerank"}:
            return await super().call(operation, payload, timeout)
        self.calls.append((operation, deepcopy(payload), timeout))
        if operation == "retrieve":
            value = report(payload["query"], conditions=payload["conditions"])
            value["results"] = [
                deepcopy(row)
                for row in self.rows
                if self.condition(row["dataset_id"], payload["conditions"])
                != "outside"
            ][: payload["top_k"]]
            return value
        if operation == "condition_states":
            parts = {
                identifier: self.parts(identifier, payload["conditions"])
                for identifier in payload["ids"]
            }
            return {
                "manifest_sha256": "b" * 64,
                "states": {k: combine(v.values()) for k, v in parts.items()},
                "parts": parts,
            }
        return {
            "model_revision": MODEL_REVISION,
            "order": list(reversed(range(len(payload["passages"])))),
        }


class ConversationConditionRegressionTests(unittest.TestCase):
    def setUp(self):
        self.backend = MetadataBackend()
        self.fixture = ConversationHTTPFixture(self, self.backend)

    def turn(
        self, query: str, *, state: dict[str, Any] | None = None, **plan: Any
    ):
        self.backend.plan = {**PLAN, **plan}
        response = self.fixture.turn(query=query, state=state or {}, top_k=20)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_year_followup_preserves_topic_and_dataset_coverage(self):
        row = self.backend.rows[0]
        context = {
            "resource_id": IDS[6],
            "name": "Observations published in 2020",
            "format": "CSV",
            "url": row["url"] + "/resource/" + IDS[6],
            "columns": ["2020 reference", "temperature"],
            "excerpt": "",
        }
        row["resource_context"] = [context]
        first = self.turn(
            "找 2020 到 2025 年的氣候資料",
            roles={"2020 到 2025 年": "include"},
        )
        self.assertEqual(
            [
                (IDS.index(card["dataset_id"]), card["condition_status"])
                for card in first["search"]["cards"]
            ],
            [
                (5, "match"),
                (2, "match"),
                (1, "match"),
                (0, "match"),
                (4, "unknown"),
                (3, "unknown"),
            ],
        )
        second = self.turn(
            "我要2024年的",
            state=first["state"],
            kind="refine",
            topic=None,
            roles={"2024年": "include"},
        )
        self.assertEqual(second["state"]["topic"], "氣候")
        self.assertEqual(
            second["state"]["time"], {"start": "2024", "end": "2024"}
        )
        retrieved = [p for op, p, _ in self.backend.calls if op == "retrieve"]
        self.assertEqual([p["query"] for p in retrieved], ["氣候", "氣候"])
        self.assertEqual(
            [p["conditions"] for p in retrieved],
            [
                {"time": {"start": "2020-01-01", "end": "2025-12-31"}},
                {"time": {"start": "2024-01-01", "end": "2024-12-31"}},
            ],
        )
        search = second["search"]
        self.assertEqual(
            search["parsed_conditions"], search["applied_conditions"]
        )
        self.assertEqual(search["filter_scope"], "index_prefilter")
        self.assertEqual(
            search["condition_counts"],
            {"match": 3, "unknown": 2, "outside": 0, "not_checked": 0},
        )
        cards = search["cards"]
        self.assertEqual(
            [(c["dataset_id"], c["condition_status"]) for c in cards],
            [
                (IDS[5], "match"),
                (IDS[2], "match"),
                (IDS[0], "match"),
                (IDS[4], "unknown"),
                (IDS[3], "unknown"),
            ],
        )
        self.assertEqual(
            [c["temporal_coverage"] for c in cards],
            [
                {**coverage, "source": "metadata"}
                for coverage in (
                    {"start": "2024", "end": "2024", "status": "complete"},
                    {"start": "2024", "end": None, "status": "partial"},
                    {"start": "2020", "end": "2025", "status": "complete"},
                    {
                        "start": "2024-02-30",
                        "end": "2024",
                        "status": "invalid",
                    },
                    {"start": None, "end": None, "status": "absent"},
                )
            ],
        )
        self.assertIn("unknown_condition_results_retained", search["warnings"])
        self.assertEqual(cards[2]["resource_context"], [context])
        self.assertTrue(
            all(
                card["resource_context"] == []
                for index, card in enumerate(cards)
                if index != 2
            )
        )

    def test_year_and_format_refinements_preserve_the_other_condition(self):
        first = self.turn(
            "找 2020 到 2025 年的氣候 CSV 資料",
            roles={"2020 到 2025 年": "include", "CSV": "include"},
        )
        second = self.turn(
            "我要2024年的",
            state=first["state"],
            kind="refine",
            topic=None,
            roles={"2024年": "include"},
        )
        self.assertEqual(second["state"]["formats"], formats(["CSV"]))
        self.assertEqual(
            [
                (c["dataset_id"], c["condition_status"])
                for c in second["search"]["cards"]
            ],
            [
                (IDS[2], "match"),
                (IDS[0], "match"),
                (IDS[4], "unknown"),
                (IDS[3], "unknown"),
            ],
        )
        third = self.turn(
            "只要 PDF",
            state=second["state"],
            kind="refine",
            topic=None,
            roles={"PDF": "only"},
        )
        self.assertEqual(
            third["state"]["time"], {"start": "2024", "end": "2024"}
        )
        self.assertEqual(
            third["search"]["applied_conditions"]["formats"],
            formats(["PDF"]),
        )
        self.assertEqual(
            [
                (c["dataset_id"], c["condition_status"])
                for c in third["search"]["cards"]
            ],
            [(IDS[5], "match")],
        )

    def test_explicit_clears_and_new_search_do_not_reuse_old_conditions(self):
        first = self.turn(
            "找 2024 年的氣候 CSV 資料",
            roles={"2024 年": "include", "CSV": "include"},
        )
        second = self.turn(
            "取消時間限制",
            state=first["state"],
            kind="refine",
            topic=None,
            roles={"取消時間限制": "remove"},
        )
        self.assertIsNone(second["state"]["time"])
        self.assertEqual(second["state"]["formats"], formats(["CSV"]))
        self.assertEqual(
            [
                (IDS.index(c["dataset_id"]), c["condition_status"])
                for c in second["search"]["cards"]
            ],
            # Confirmed CSV matches first; the possible CSV dataset stays.
            [
                (4, "match"),
                (3, "match"),
                (2, "match"),
                (1, "match"),
                (0, "match"),
                (6, "unknown"),
            ],
        )
        third = self.turn(
            "不限格式",
            state=second["state"],
            kind="refine",
            topic=None,
            roles={"不限格式": "remove"},
        )
        self.assertEqual(third["search"]["filter_scope"], "none")
        self.assertIsNone(third["search"]["applied_conditions"])
        self.assertEqual(len(third["search"]["cards"]), 7)
        self.assertEqual(
            {c["condition_status"] for c in third["search"]["cards"]},
            {"not_checked"},
        )
        for query, state, topic in (
            ("換找水質資料", first["state"], "水質"),
            ("找氣候資料", None, "氣候"),
        ):
            with self.subTest(query=query):
                fresh = self.turn(query, state=state, topic=topic)
                self.assertEqual(fresh["state"]["topic"], topic)
                self.assertIsNone(fresh["state"]["time"])
                self.assertIsNone(fresh["state"]["formats"])
                self.assertEqual(fresh["search"]["filter_scope"], "none")
                self.assertIsNone(fresh["search"]["applied_conditions"])
                self.assertCountEqual(
                    [card["dataset_id"] for card in fresh["search"]["cards"]],
                    IDS[:7],
                )


class FormatConditionAcceptanceTests(unittest.TestCase):
    """#304 multi-turn example over declared metadata, CPU only.

    One entry per resource; "" is a resource without a declared format.
    """

    PROFILES = (
        ("2024", "2024", "complete", ["CSV", "PDF"]),  # A
        ("2024", "2024", "complete", ["JSON"]),  # B
        ("2024", "2024", "complete", ["JSON", ""]),  # C: incomplete
        ("2024", "2024", "complete", ["CSV", "ZIP"]),  # D
        ("2025", "2025", "complete", ["CSV", "JSON"]),  # E
        ("2025", "2025", "complete", ["CSV", "JSON", "ZIP"]),  # F
        ("2025", "2025", "complete", ["CSV", "PDF"]),  # G
    )

    def setUp(self):
        self.backend = MetadataBackend(self.PROFILES)
        self.fixture = ConversationHTTPFixture(self, self.backend)

    def turn(
        self, query: str, *, state: dict[str, Any] | None = None, **plan: Any
    ):
        self.backend.plan = {**PLAN, **plan}
        response = self.fixture.turn(query=query, state=state or {}, top_k=20)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def cards(self, value: dict[str, Any]):
        return {
            IDS.index(c["dataset_id"]): (
                c["condition_status"],
                c["condition_parts"],
            )
            for c in value["search"]["cards"]
        }

    def test_explicit_all_wording_commits_every_format(self):
        # Reported: the model read 要有 CSV 也要有 PDF as any one of them.
        value = self.turn(
            "河川資料，要有 CSV 也要有 PDF，但不要 ZIP 跟 SHP，2023 年第一季",
            topic="河川",
            roles={
                "CSV": "include",
                "PDF": "include",
                "ZIP": "exclude",
                "SHP": "exclude",
                "2023 年第一季": "include",
            },
        )
        self.assertEqual(
            (
                formats(["CSV", "PDF"], mode="all", exclude=["ZIP", "SHP"]),
                {"start": "2023-01", "end": "2023-03"},
            ),
            (value["state"]["formats"], value["state"]["time"]),
        )
        self.assertEqual(
            value["search"]["applied_conditions"]["formats"],
            value["state"]["formats"],
        )
        # The reported plan still replays to the committed state.
        self.assertEqual("all", value["plan"]["formats"]["include"]["mode"])
        for query, mode in (
            ("找河川資料，CSV 和 PDF 兩個都要", "all"),
            ("找河川資料，CSV 或 PDF 任一即可", "any"),
            ("找河川資料，CSV 和 PDF 其中一個可有可無", "any"),
            ("找有 CSV 和 PDF 的河川資料", "any"),
        ):
            with self.subTest(query=query):
                value = self.turn(
                    query,
                    topic="河川",
                    roles={"CSV": "include", "PDF": "include"},
                )
                self.assertEqual(
                    formats(["CSV", "PDF"], mode=mode),
                    value["state"]["formats"],
                )

    def test_any_all_exclude_followups_keep_and_replace_groups(self):
        year = {"time": "match", "formats": "match"}
        first = self.turn(
            "找2024年的水質資料，CSV或JSON，但整個資料集不要ZIP",
            topic="水質",
            roles={
                "2024年": "include",
                "CSV": "include",
                "JSON": "include",
                "ZIP": "exclude",
            },
        )
        self.assertEqual(
            first["state"]["formats"],
            formats(["CSV", "JSON"], exclude=["ZIP"]),
        )
        self.assertEqual(
            self.cards(first),
            {
                0: ("match", year),
                1: ("match", year),
                2: ("unknown", {"time": "match", "formats": "unknown"}),
            },
        )
        second = self.turn(
            "改成2025年，其他條件一樣",
            roles={"2025年": "include"},
            state=first["state"],
            kind="refine",
            topic=None,
        )
        self.assertEqual(second["state"]["formats"], first["state"]["formats"])
        self.assertEqual(
            self.cards(second), {4: ("match", year), 6: ("match", year)}
        )
        third = self.turn(
            "格式改為CSV和JSON都要，其他條件一樣",
            roles={"CSV": "only", "JSON": "only"},
            state=second["state"],
            kind="refine",
            topic=None,
        )
        self.assertEqual(
            third["state"]["formats"],
            formats(["CSV", "JSON"], mode="all", exclude=["ZIP"]),
        )
        self.assertEqual(third["state"]["time"], second["state"]["time"])
        self.assertEqual(self.cards(third), {4: ("match", year)})
        fourth = self.turn(
            "不用排除 ZIP 了",
            roles={"ZIP": "remove"},
            state=third["state"],
            kind="refine",
            topic=None,
        )
        self.assertEqual(
            fourth["state"]["formats"],
            formats(["CSV", "JSON"], mode="all"),
        )
        self.assertEqual(
            self.cards(fourth), {4: ("match", year), 5: ("match", year)}
        )
        conflict = self.turn(
            "也不要CSV",
            state=fourth["state"],
            kind="refine",
            topic=None,
            roles={"CSV": "exclude"},
        )
        self.assertEqual(conflict["status"], "ok")
        self.assertEqual(conflict["reason"], "none")
        expected = formats(["JSON"], exclude=["CSV"])
        self.assertEqual(
            conflict["state"], {**fourth["state"], "formats": expected}
        )
        self.assertEqual(
            expected,
            conflict["search"]["applied_conditions"]["formats"],
        )


AT = "2026-12-05T12:00:00Z"
# Area keys pair a mode with a county code, so name the code once.
TAIPEI_CITY = "10015"
TAIPEI_PREFERENCE = f"prefer:{TAIPEI_CITY}"


class RankedIndex(ConversationFixture):
    """An index of ranked datasets that excludes, during recall, the
    withdrawn IDs a retrieve request names."""

    def __init__(self, count: int):
        super().__init__()
        template = report("氣候", count=1)["results"][0]
        self.rows = []
        for number in range(1, count + 1):
            name = f"ranked-{number}"
            self.rows.append(
                {
                    **deepcopy(template),
                    "dataset_id": f"00000000-0000-4000-8000-{number:012d}",
                    "name": name,
                    "title": f"第 {number} 名的氣候資料",
                    "url": "https://data.depositar.io/dataset/" + name,
                    "rank_fusion_score": 1.0 / number,
                }
            )

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        if operation != "retrieve":
            return await super().call(operation, payload, timeout)
        self.calls.append((operation, deepcopy(payload), timeout))
        excluded = set(payload.get("withdrawn", ()))
        value = report(payload["query"], conditions=payload["conditions"])
        value["results"] = [
            deepcopy(row)
            for row in self.rows
            if row["dataset_id"] not in excluded
        ][: payload["top_k"]]
        return value


class WithdrawalTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.withdraw(version=0)
        catalog.clear()
        self.addCleanup(catalog.clear)
        self.backend = ConversationFixture()
        self.backend.plan["roles"] = {"2025 年": "include"}
        self.fixture = ConversationHTTPFixture(
            self,
            self.backend,
            query="找 2025 年的氣候資料",
            eligibility_root=self.root,
        )

    def withdraw(self, *ids: str, version: int = 1):
        (self.root / eligibility.FILE_NAME).write_bytes(
            eligibility.encode(
                version,
                {
                    key: {"evidence": "private", "observed_at": AT}
                    for key in ids
                },
            )
        )

    def test_metrics_read_projected_freshness_and_entry_count(self):
        response = self.fixture.client.get("/metrics")
        self.assertEqual(200, response.status_code)
        self.assertIn(
            "depositar_eligibility_checked_timestamp_seconds 0\n",
            response.text,
        )
        self.withdraw(IDS[0])
        (self.root / eligibility.CHECKED_AT).write_text("1796472000")
        response = self.fixture.client.get("/metrics")
        self.assertEqual(200, response.status_code)
        self.assertIn(
            "depositar_eligibility_checked_timestamp_seconds 1796472000\n",
            response.text,
        )
        self.assertIn("depositar_eligibility_entries 1\n", response.text)
        self.assertEqual(
            401, self.fixture.client.get("/v1/version").status_code
        )
        (self.root / eligibility.FILE_NAME).write_text("{")
        self.assertEqual(503, self.fixture.client.get("/metrics").status_code)

    def test_withdrawal_during_condition_verification_rebuilds_the_ranking(
        self,
    ):
        original = self.backend.call
        warned = False
        ranked = []

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            if operation == "condition_states" and warned:
                self.withdraw(IDS[0])
            if operation == "rerank":
                ranked.append(payload["passages"])
                return rank_scores([2.0] * len(payload["passages"]))
            return value

        self.backend.call = call
        self.fixture.headers["X-Depositar-Session"] = "b" * 64
        self.fixture.headers[SESSION_EXPIRY_HEADER] = str(
            int(time.time() * 1000) + 60_000
        )
        self.assertEqual(200, self.fixture.turn().status_code)
        warned = True
        response = self.fixture.turn()
        self.assertEqual(200, response.status_code, response.text)
        search = response.json()["search"]
        self.assertEqual(
            IDS[1:5], [card["dataset_id"] for card in search["cards"]]
        )
        self.assertEqual([5, 4], [len(group) for group in ranked])
        self.assertEqual(ranked[0][1:], ranked[1])
        self.assertEqual(4, search["candidate_count"])
        self.assertEqual(4, search["relevant_count"])
        self.assertEqual(4, search["condition_counts"]["match"])
        self.assertEqual(0, search["condition_counts"]["unknown"])

    def test_withdrawal_during_reranking_fails_closed(self):
        original = self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                self.withdraw(IDS[0])
            return await original(operation, payload, timeout)

        self.backend.call = call
        response = self.fixture.turn()
        self.assertEqual(503, response.status_code)
        self.assertIsNone(response.json()["search"])

    def test_unrelated_withdrawal_during_ranking_keeps_cards_and_counts(self):
        before = self.fixture.turn().json()["search"]
        original = self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                self.withdraw("00000000-0000-4000-8000-000000000099")
            return await original(operation, payload, timeout)

        self.backend.call = call
        response = self.fixture.turn()
        self.assertEqual(200, response.status_code, response.text)
        after = response.json()["search"]
        for field in ("cards", "candidate_count", "condition_counts"):
            self.assertEqual(before[field], after[field])

    def test_withdrawn_datasets_never_reach_cards_or_condition_checks(self):
        # This index ignores the exclusion, as when a dataset is withdrawn
        # after recall; the final recheck must still remove it.
        before = self.fixture.turn(top_k=5).json()["search"]["cards"]
        withdrawn = before[0]["dataset_id"]
        self.withdraw(withdrawn)
        self.backend.calls.clear()
        response = self.fixture.turn(top_k=5)
        self.assertEqual(200, response.status_code, response.text)
        ids = [
            card["dataset_id"] for card in response.json()["search"]["cards"]
        ]
        self.assertNotIn(withdrawn, ids)
        self.assertEqual(
            [card["dataset_id"] for card in before[1:]], ids[: len(before) - 1]
        )
        checked = [
            call[1]["ids"]
            for call in self.backend.calls
            if call[0] == "condition_states"
        ]
        self.assertTrue(checked)
        self.assertNotIn(withdrawn, checked[0])
        version = self.fixture.client.get(
            "/v1/version", headers=self.fixture.headers
        ).json()
        self.assertEqual(
            {"version": 1, "count": 1},
            {key: version["eligibility"][key] for key in ("version", "count")},
        )

    def test_withdrawn_top_candidates_leave_full_eligible_results(self):
        # Twenty withdrawn datasets rank first, as many as the largest
        # candidate request; public datasets follow them.
        backend = RankedIndex(30)
        fixture = ConversationHTTPFixture(
            self, backend, eligibility_root=self.root
        )
        withdrawn = [row["dataset_id"] for row in backend.rows[:20]]
        self.withdraw(*withdrawn)
        response = fixture.turn(top_k=5)
        self.assertEqual(200, response.status_code, response.text)
        value = response.json()["search"]
        self.assertEqual(
            [row["dataset_id"] for row in backend.rows[20:25]],
            [card["dataset_id"] for card in value["cards"]],
        )
        self.assertEqual(10, value["candidate_count"])
        self.assertEqual(
            [sorted(withdrawn)],
            [
                payload["withdrawn"]
                for operation, payload, _ in backend.calls
                if operation == "retrieve"
            ],
        )

    def test_unreadable_or_unmounted_list_fails_closed(self):
        for prepare in (
            (self.root / eligibility.FILE_NAME).unlink,
            lambda: (self.root / eligibility.FILE_NAME).write_bytes(b"{}"),
            lambda: self.withdraw(IDS[0], version=0),
        ):
            with self.subTest(prepare=prepare):
                prepare()
                self.backend.calls.clear()
                response = self.fixture.turn()
                self.assertEqual(503, response.status_code, response.text)
                self.assertEqual("unavailable", response.json()["status"])
                self.assertIsNone(response.json()["search"])
                # Nothing retrieved goes on to conditions or reranking.
                self.assertFalse(
                    {"condition_states", "rerank"}
                    & {call[0] for call in self.backend.calls}
                )
                self.assertEqual(
                    503,
                    self.fixture.client.get(
                        "/v1/version", headers=self.fixture.headers
                    ).status_code,
                )
        unmounted = ConversationHTTPFixture(
            self, ConversationFixture(), eligibility_root=self.root / "absent"
        )
        response = unmounted.turn()
        self.assertEqual(503, response.status_code, response.text)

    def test_explicit_empty_list_allows_search(self):
        response = self.fixture.turn()
        self.assertEqual(200, response.status_code, response.text)
        version = self.fixture.client.get(
            "/v1/version", headers=self.fixture.headers
        ).json()
        self.assertEqual(eligibility.EMPTY.report(), version["eligibility"])
